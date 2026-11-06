"""Modelo roteirizado, sem rede, para os testes e o CI.

O roteiro diz o que cada chamada devolve: um objeto, um texto cru (para simular resposta inválida),
uma exceção da porta (indisponível, tempo esgotado) ou uma função, para responder com o que só
existe durante a execução, como o código de um chamado recém-criado. Como o texto passa pelo mesmo
`parse_json_object` e o pedido pelo mesmo `check_request` do Ollama, o Fake não é mais gentil que o
provedor real: é o que permite usar o mesmo conjunto de testes de contrato nos dois.

Os vetores do Fake contam palavras: textos que dividem palavras ficam parecidos, e os outros não.
Basta para testar o caminho da busca, mas não diz nada sobre a qualidade dela: isso só o modelo real
mede, em `evals/medir_busca.py`.
"""

import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.domain.knowledge import EMBEDDING_DIMENSIONS
from app.domain.text import normalize_text
from app.llm.port import (
    Embeddings,
    LLMError,
    Message,
    StructuredReply,
    check_embedding_request,
    check_request,
    parse_json_object,
)

_EMBEDDING_CONTEXT_TOKENS = 4096

ScriptStep = (
    Mapping[str, Any] | str | LLMError | Callable[[Sequence[Message]], Mapping[str, Any] | str]
)


def _word_count_vector(text: str) -> tuple[float, ...]:
    counts = [0.0] * EMBEDDING_DIMENSIONS
    for word in re.findall(r"\w+", normalize_text(text)):
        digest = hashlib.sha256(word.encode()).digest()
        counts[int.from_bytes(digest[:4]) % EMBEDDING_DIMENSIONS] += 1.0
    norm = math.sqrt(sum(count * count for count in counts))
    # Texto sem nenhuma palavra: um vetor qualquer, porque o vetor zero não tem direção.
    return (1.0, *counts[1:]) if norm == 0 else tuple(count / norm for count in counts)


class FakeScriptExhausted(Exception):
    """O teste chamou mais vezes que o roteiro previa. De propósito não é um `LLMError`: nenhum
    tratamento de falha do modelo pode confundir um teste mal escrito com uma falha simulada."""


@dataclass(frozen=True, slots=True)
class RecordedCall:
    messages: tuple[Message, ...]
    schema: Mapping[str, Any]
    max_output_tokens: int


class FakeLLM:
    def __init__(
        self,
        script: Iterable[ScriptStep] = (),
        *,
        model: str = "fake",
        context_tokens: int = 8192,
        warm_up_error: LLMError | None = None,
        embedding_errors: Iterable[LLMError] = (),
    ) -> None:
        self._script = iter(script)
        self._model = model
        self._context_tokens = context_tokens
        self._warm_up_error = warm_up_error
        self._embedding_errors = iter(embedding_errors)
        self.calls: list[RecordedCall] = []
        self.embedded: list[tuple[str, ...]] = []

    def complete(
        self,
        messages: Sequence[Message],
        schema: Mapping[str, Any],
        *,
        max_output_tokens: int,
    ) -> StructuredReply:
        check_request(
            messages, context_tokens=self._context_tokens, max_output_tokens=max_output_tokens
        )
        self.calls.append(RecordedCall(tuple(messages), schema, max_output_tokens))
        try:
            step = next(self._script)
        except StopIteration:
            raise FakeScriptExhausted("o roteiro do FakeLLM acabou") from None
        if isinstance(step, LLMError):
            raise step
        if callable(step):
            step = step(messages)
        text = step if isinstance(step, str) else json.dumps(step, ensure_ascii=False)
        return StructuredReply(
            data=parse_json_object(text),
            model=self._model,
            # Só para os totais não serem zero; não é contagem de verdade.
            input_tokens=sum(len(message.content) for message in messages),
            output_tokens=len(text),
            duration_ms=0,
        )

    def embed(self, texts: Sequence[str]) -> Embeddings:
        check_embedding_request(texts, context_tokens=_EMBEDDING_CONTEXT_TOKENS)
        self.embedded.append(tuple(texts))
        error = next(self._embedding_errors, None)
        if error is not None:
            raise error
        vectors = tuple(_word_count_vector(text) for text in texts)
        return Embeddings(vectors=vectors, model=self._model, duration_ms=0)

    def warm_up(self) -> None:
        if self._warm_up_error is not None:
            raise self._warm_up_error
