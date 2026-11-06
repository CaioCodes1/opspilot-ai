"""O caminho que o backend usa para pedir saída estruturada, com limite de tentativas.

`request_structured` também valida: ou sai um valor que cumpre o contrato, ou sai um `LLMError`.
`complete_with_retries` devolve o objeto cru, para o laço do agente: ali, a proposta fora do
contrato não é falha do provedor, é uma recusa que precisa passar pela política e ficar registrada.
"""

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.llm.port import (
    Embeddings,
    LLMError,
    LLMInvalidResponse,
    LLMProvider,
    Message,
    StructuredReply,
)

DEFAULT_MAX_ATTEMPTS = 2
_PAUSE_BETWEEN_ATTEMPTS_S = 1.0


@dataclass(frozen=True, slots=True)
class StructuredOutcome[T: BaseModel]:
    value: T
    model: str
    input_tokens: int
    output_tokens: int
    duration_ms: int
    attempts: int


def _with_retries[R](
    attempt: Callable[[], R], max_attempts: int, sleep: Callable[[float], None]
) -> tuple[R, int]:
    """Com temperatura 0, repetir o mesmo pedido tende a repetir a resposta: o que a repetição
    resolve é falha passageira, não resposta ruim. Por isso o limite é baixo, e o tempo no pior caso
    é `max_attempts` vezes o prazo de cada chamada."""
    if max_attempts < 1:
        raise ValueError("max_attempts precisa ser pelo menos 1")
    failure: LLMError = LLMInvalidResponse("nenhuma tentativa foi feita")
    for number in range(1, max_attempts + 1):
        try:
            return attempt(), number
        except LLMError as error:
            if not error.retryable:
                raise
            failure = error
        if number < max_attempts:
            sleep(_PAUSE_BETWEEN_ATTEMPTS_S)
    raise failure


def complete_with_retries(
    provider: LLMProvider,
    messages: Sequence[Message],
    schema: Mapping[str, Any],
    *,
    max_output_tokens: int,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[StructuredReply, int]:
    return _with_retries(
        lambda: provider.complete(messages, schema, max_output_tokens=max_output_tokens),
        max_attempts,
        sleep,
    )


def embed_with_retries(
    provider: LLMProvider,
    texts: Sequence[str],
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
) -> Embeddings:
    embeddings, _ = _with_retries(lambda: provider.embed(texts), max_attempts, sleep)
    return embeddings


def request_structured[T: BaseModel](
    provider: LLMProvider,
    messages: Sequence[Message],
    output: type[T],
    *,
    max_output_tokens: int,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
) -> StructuredOutcome[T]:
    schema = output.model_json_schema()
    started = time.perf_counter()

    def attempt() -> tuple[StructuredReply, T]:
        reply = provider.complete(messages, schema, max_output_tokens=max_output_tokens)
        try:
            return reply, output.model_validate(reply.data)
        except ValidationError:
            # O erro do Pydantic repete o que o modelo escreveu: fica fora da exceção e do log.
            pass
        raise LLMInvalidResponse("a resposta não cumpre o contrato")

    (reply, value), attempts = _with_retries(attempt, max_attempts, sleep)
    return StructuredOutcome(
        value=value,
        model=reply.model,
        input_tokens=reply.input_tokens,
        output_tokens=reply.output_tokens,
        duration_ms=round((time.perf_counter() - started) * 1000),
        attempts=attempts,
    )
