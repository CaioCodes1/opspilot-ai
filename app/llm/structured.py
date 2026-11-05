"""O caminho que o backend usa para pedir saída estruturada: o contrato é um modelo Pydantic.

Aqui ficam as duas garantias que nenhum provedor dá: a validação da resposta e o limite de
tentativas. Ou sai um valor que cumpre o contrato, ou sai um `LLMError`. Não existe um terceiro
caminho, como um valor padrão, que uma falha pudesse usar para parecer um resultado válido.
"""

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from app.llm.port import LLMError, LLMInvalidResponse, LLMProvider, Message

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


def request_structured[T: BaseModel](
    provider: LLMProvider,
    messages: Sequence[Message],
    output: type[T],
    *,
    max_output_tokens: int,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
) -> StructuredOutcome[T]:
    """Tenta até `max_attempts` vezes. Com temperatura 0, repetir o mesmo pedido tende a repetir a
    resposta: o que a repetição resolve é falha passageira, não resposta ruim. Por isso o limite é
    baixo, e o tempo no pior caso é `max_attempts` vezes o prazo de cada chamada."""
    if max_attempts < 1:
        raise ValueError("max_attempts precisa ser pelo menos 1")
    schema = output.model_json_schema()
    started = time.perf_counter()
    failure: LLMError = LLMInvalidResponse("nenhuma tentativa foi feita")
    for attempt in range(1, max_attempts + 1):
        try:
            reply = provider.complete(messages, schema, max_output_tokens=max_output_tokens)
            value = output.model_validate(reply.data)
        except ValidationError:
            # O erro do Pydantic repete o que o modelo escreveu: fica fora da exceção e do log.
            failure = LLMInvalidResponse("a resposta não cumpre o contrato")
        except LLMError as error:
            if not error.retryable:
                raise
            failure = error
        else:
            return StructuredOutcome(
                value=value,
                model=reply.model,
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
                duration_ms=round((time.perf_counter() - started) * 1000),
                attempts=attempt,
            )
        if attempt < max_attempts:
            sleep(_PAUSE_BETWEEN_ATTEMPTS_S)
    raise failure
