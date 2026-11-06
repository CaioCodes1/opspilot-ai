"""Adaptador do Ollama: a tradução entre a porta e `POST /api/chat` e `POST /api/embed`.

Tudo o que é específico do Ollama fica neste arquivo: `format`, `options`, `done_reason`,
`prompt_eval_count`, os códigos de resposta e as exceções do `httpx2`.
"""

import math
import time
from collections.abc import Mapping, Sequence
from types import TracebackType
from typing import Any, Self

import httpx2

from app.core.config import LLMSettings
from app.domain.knowledge import EMBEDDING_DIMENSIONS
from app.llm.port import (
    Embeddings,
    LLMInvalidResponse,
    LLMRejected,
    LLMTimeout,
    LLMUnavailable,
    Message,
    StructuredReply,
    check_embedding_request,
    check_request,
    parse_json_object,
)

# As opções medidas no spike. Com temperatura 0, o modelo sempre escolhe o token mais provável.
_TEMPERATURE = 0
_SEED = 42
# Na GPU, os dois modelos se expulsam e toda troca recarrega do disco. Na CPU, convivem: 0 recargas
# em 5 ciclos, e a busca em 0,07 s (`docs/spike.md`).
_EMBEDDING_OPTIONS = {"num_gpu": 0, "num_ctx": 4096}
_WARM_UP_TEXT = "aquecimento"


class OllamaProvider:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        embedding_model: str = "bge-m3",
        keep_alive: str = "1h",
        context_tokens: int = 8192,
        connect_timeout_s: float = 2.0,
        request_timeout_s: float = 180.0,
        warm_up_timeout_s: float = 300.0,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._model = model
        self._embedding_model = embedding_model
        self._keep_alive = keep_alive
        self._context_tokens = context_tokens
        self._connect_timeout_s = connect_timeout_s
        self._request_timeout_s = request_timeout_s
        self._warm_up_timeout_s = warm_up_timeout_s
        # trust_env=False: o Ollama é local, e um proxy no ambiente receberia as mensagens.
        try:
            self._client = httpx2.Client(base_url=base_url, trust_env=False, transport=transport)
        except httpx2.InvalidURL:
            raise LLMRejected("a URL do Ollama é inválida") from None

    @classmethod
    def from_settings(cls, settings: LLMSettings) -> Self:
        return cls(
            base_url=settings.ollama_url,
            model=settings.ollama_model,
            embedding_model=settings.ollama_embedding_model,
            keep_alive=settings.ollama_keep_alive,
            context_tokens=settings.ollama_num_ctx,
            connect_timeout_s=settings.llm_connect_timeout_s,
            request_timeout_s=settings.llm_request_timeout_s,
            warm_up_timeout_s=settings.llm_warm_up_timeout_s,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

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
        started = time.perf_counter()
        payload = self._post_chat(
            {
                "messages": [{"role": m.role, "content": m.content} for m in messages],
                "format": dict(schema),
                "options": {
                    "temperature": _TEMPERATURE,
                    "seed": _SEED,
                    "num_ctx": self._context_tokens,
                    # Sem teto, a gramática aceita espaços em branco até encher o contexto.
                    "num_predict": max_output_tokens,
                },
            },
            timeout_s=self._request_timeout_s,
        )
        duration_ms = round((time.perf_counter() - started) * 1000)
        # Cortado pelo teto, o JSON até poderia estar completo, mas não dá para confiar nele.
        if payload.get("done_reason") == "length":
            raise LLMInvalidResponse("a resposta foi cortada pelo limite de tokens")
        return StructuredReply(
            data=parse_json_object(_content_of(payload)),
            model=self._model,
            input_tokens=_token_count(payload, "prompt_eval_count"),
            output_tokens=_token_count(payload, "eval_count"),
            duration_ms=duration_ms,
        )

    def embed(self, texts: Sequence[str]) -> Embeddings:
        check_embedding_request(texts, context_tokens=_EMBEDDING_OPTIONS["num_ctx"])
        started = time.perf_counter()
        payload = self._post_embed(texts, timeout_s=self._request_timeout_s)
        return Embeddings(
            vectors=_vectors_of(payload, expected=len(texts)),
            model=self._embedding_model,
            duration_ms=round((time.perf_counter() - started) * 1000),
        )

    def warm_up(self) -> None:
        # Sem mensagens, o Ollama só carrega o modelo. O `num_ctx` precisa ser o mesmo das chamadas
        # seguintes: com outro valor, a primeira delas recarregaria o modelo do disco.
        self._post_chat(
            {"messages": [], "options": {"num_ctx": self._context_tokens}},
            timeout_s=self._warm_up_timeout_s,
        )
        self._post_embed([_WARM_UP_TEXT], timeout_s=self._warm_up_timeout_s)

    def _post_chat(self, fields: dict[str, Any], *, timeout_s: float) -> dict[str, Any]:
        body = {"model": self._model, "stream": False, "keep_alive": self._keep_alive, **fields}
        return self._post("/api/chat", body, timeout_s=timeout_s)

    def _post_embed(self, texts: Sequence[str], *, timeout_s: float) -> dict[str, Any]:
        body = {
            "model": self._embedding_model,
            "keep_alive": self._keep_alive,
            "input": list(texts),
            # Sem isto, o Ollama corta o que não couber e responde normalmente.
            "truncate": False,
            "options": _EMBEDDING_OPTIONS,
        }
        return self._post("/api/embed", body, timeout_s=timeout_s)

    def _post(self, path: str, body: dict[str, Any], *, timeout_s: float) -> dict[str, Any]:
        timeout = httpx2.Timeout(timeout_s, connect=self._connect_timeout_s)
        try:
            response = self._client.post(path, json=body, timeout=timeout)
        except httpx2.ConnectTimeout:
            # No Windows, conectar numa porta fechada não recusa na hora: ele repete o SYN por
            # cerca de 2 s. Conexão que não completa é Ollama fora do ar, não modelo lento.
            raise LLMUnavailable("não foi possível falar com o Ollama") from None
        except httpx2.TimeoutException:
            raise LLMTimeout("o modelo não respondeu dentro do prazo") from None
        except httpx2.HTTPError:
            raise LLMUnavailable("não foi possível falar com o Ollama") from None
        status = response.status_code
        if status == httpx2.codes.TOO_MANY_REQUESTS or status >= httpx2.codes.INTERNAL_SERVER_ERROR:
            # Aqui entra o 500 de falta de memória ao carregar o modelo.
            raise LLMUnavailable(f"o Ollama respondeu com o código {status}")
        if status != httpx2.codes.OK:
            raise LLMRejected(f"o Ollama recusou o pedido com o código {status}")
        return parse_json_object(response.text)


def _content_of(payload: Mapping[str, Any]) -> str:
    message = payload.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise LLMInvalidResponse("a resposta não traz o conteúdo da mensagem")
    return content


def _is_finite_number(value: object) -> bool:
    # bool é subclasse de int. E o `json` do Python aceita NaN, que o pgvector recusa.
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _vectors_of(payload: Mapping[str, Any], *, expected: int) -> tuple[tuple[float, ...], ...]:
    vectors = payload.get("embeddings")
    if not isinstance(vectors, list) or len(vectors) != expected:
        raise LLMInvalidResponse("a resposta não traz um vetor por texto")
    for vector in vectors:
        if not isinstance(vector, list) or len(vector) != EMBEDDING_DIMENSIONS:
            raise LLMInvalidResponse("o vetor não tem o tamanho esperado")
        if not all(_is_finite_number(value) for value in vector):
            raise LLMInvalidResponse("o vetor não é numérico")
    return tuple(tuple(float(value) for value in vector) for vector in vectors)


def _token_count(payload: Mapping[str, Any], field: str) -> int:
    value = payload.get(field)
    # Contador ausente é falta de telemetria, não resposta inválida. bool é subclasse de int.
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0
