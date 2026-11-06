"""A porta do modelo de linguagem: mensagens e um JSON Schema entram, um objeto JSON sai.

Quem usa a porta não sabe qual é o provedor. Por isso nada específico dele passa daqui: nem campo
da resposta, nem exceção da biblioteca HTTP. Toda falha vira um `LLMError` com um código fixo, e
esse código é o que vai para `agent_runs.error_code`.

A porta entrega um objeto JSON, mas não garante que ele cumpre o contrato: o modelo pode estar
comprometido, então quem valida é o backend, em `app/llm/structured.py`.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, Protocol

# Por mensagem, o provedor acrescenta os marcadores de papel do modelo. Folga, não medida exata.
_MESSAGE_OVERHEAD_TOKENS = 16


@dataclass(frozen=True, slots=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class StructuredReply:
    data: dict[str, Any]
    model: str
    input_tokens: int
    output_tokens: int
    duration_ms: int


@dataclass(frozen=True, slots=True)
class Embeddings:
    """Um vetor por texto, na mesma ordem. O modelo vem junto porque vetores de modelos diferentes
    não são comparáveis, e a busca precisa saber disso."""

    vectors: tuple[tuple[float, ...], ...]
    model: str
    duration_ms: int


class LLMError(Exception):
    """Falha ao falar com o modelo. A mensagem é sempre um texto nosso, fixo: nunca o que o modelo
    respondeu nem o que o cliente escreveu, porque exceção costuma terminar em log."""

    code: ClassVar[str] = "llm_error"
    # Repetir pode dar outro resultado? Quem decide quantas vezes é `request_structured`.
    retryable: ClassVar[bool] = False


class LLMUnavailable(LLMError):
    code = "llm_unavailable"
    retryable = True


class LLMTimeout(LLMError):
    code = "llm_timeout"
    retryable = True


class LLMInvalidResponse(LLMError):
    code = "llm_invalid_response"
    retryable = True


class LLMRejected(LLMError):
    """O provedor ou o backend recusou o pedido (modelo não instalado, texto inválido).
    Repetir o mesmo pedido daria a mesma recusa."""

    code = "llm_rejected"


class LLMRequestTooLarge(LLMError):
    code = "llm_request_too_large"


class LLMProvider(Protocol):
    def complete(
        self,
        messages: Sequence[Message],
        schema: Mapping[str, Any],
        *,
        max_output_tokens: int,
    ) -> StructuredReply: ...

    def embed(self, texts: Sequence[str]) -> Embeddings:
        """Transforma textos em vetores. Como `complete`, é uma chamada ao modelo: nenhuma
        transação pode estar aberta enquanto ela roda (invariante 4)."""
        ...

    def warm_up(self) -> None:
        """Deixa o modelo pronto. Sem isto, a primeira chamada paga a carga: 57 a 130 s do disco."""
        ...


def check_request(
    messages: Sequence[Message], *, context_tokens: int, max_output_tokens: int
) -> None:
    """Recusa o que o provedor cortaria sem avisar.

    O Ollama descarta o que não cabe em `num_ctx` e responde normalmente: o modelo decidiria sem
    ter lido tudo, e isso pareceria um resultado válido. Sem o tokenizador do modelo, o limite é o
    pior caso: cada token cobre pelo menos um byte. Assim, nada que passe aqui pode ser cortado.
    """
    try:
        input_bytes = sum(len(message.content.encode()) for message in messages)
    except UnicodeEncodeError:
        raise LLMRejected("o texto não é Unicode válido") from None
    overhead = _MESSAGE_OVERHEAD_TOKENS * len(messages)
    if input_bytes + overhead + max_output_tokens > context_tokens:
        raise LLMRequestTooLarge("o pedido não cabe no contexto do modelo")


def check_embedding_request(texts: Sequence[str], *, context_tokens: int) -> None:
    """A mesma conta de `check_request`, texto a texto: um vetor calculado sobre um texto cortado
    pareceria válido e faria a busca errar sem nenhum sinal."""
    if not texts or not all(texts):
        raise LLMRejected("não há texto para transformar em vetor")
    try:
        largest = max(len(text.encode()) for text in texts)
    except UnicodeEncodeError:
        raise LLMRejected("o texto não é Unicode válido") from None
    if largest + _MESSAGE_OVERHEAD_TOKENS > context_tokens:
        raise LLMRequestTooLarge("o texto não cabe no contexto do modelo de embeddings")


def parse_json_object(text: str) -> dict[str, Any]:
    """O único jeito de transformar texto do modelo em dados. `from None` porque o erro do JSON
    guarda o documento inteiro, e ele não pode acabar no log."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise LLMInvalidResponse("a resposta não é JSON válido") from None
    if not isinstance(data, dict):
        raise LLMInvalidResponse("a resposta não é um objeto JSON")
    return data
