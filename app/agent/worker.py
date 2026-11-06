"""O worker: pega uma execução da fila, conduz até o fim e pega a próxima.

    python -m app.agent.worker

Ele existe porque carregar o modelo leva de 57 s a 2 min 10 s. A fila é o próprio Postgres, com
`FOR UPDATE SKIP LOCKED`: dois workers nunca pegam a mesma execução, e nenhum espera pelo outro. A
transação da reivindicação fecha antes de o modelo ser chamado (invariante 4), e o prazo em
`locked_until` é o que devolve à fila a execução de um worker que morreu no meio.
"""

import logging
import time
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import Engine, and_, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from app.agent.loop import AgentLimits, AgentResult, run_agent
from app.agent.records import RunNoLongerOurs, Telemetry, fail_run
from app.core.config import WorkerSettings
from app.db.models import AgentRun, ServiceRequest
from app.db.session import build_engine
from app.domain.enums import RequestStatus, RunStatus
from app.llm.ollama import OllamaProvider
from app.llm.port import LLMError, LLMProvider
from app.tools.context import RunContext

logger = logging.getLogger(__name__)

# Maior que o limite de tempo do laço, para um worker lento não perder a execução para outro.
LEASE = timedelta(minutes=15)
# Uma execução que derruba o worker não pode derrubar todos, um de cada vez, para sempre.
MAX_RUN_ATTEMPTS = 3
_POLL_SECONDS = 2.0
_INTERRUPTED = "worker_interrompido"
_INTERNAL_ERROR = "erro_interno"


def claim_next_run(engine: Engine, *, lease: timedelta = LEASE) -> RunContext | None:
    """Reivindica a próxima execução: a que está na fila, ou a de um worker cujo prazo venceu."""
    while True:
        with engine.begin() as connection:
            row = connection.execute(
                select(
                    AgentRun.id,
                    AgentRun.attempts,
                    ServiceRequest.id.label("request_id"),
                    ServiceRequest.customer_id,
                    ServiceRequest.message,
                )
                .join(ServiceRequest, ServiceRequest.id == AgentRun.request_id)
                .where(
                    or_(
                        and_(
                            AgentRun.status == RunStatus.QUEUED,
                            AgentRun.available_at <= func.now(),
                        ),
                        and_(
                            AgentRun.status == RunStatus.RUNNING,
                            AgentRun.locked_until < func.now(),
                        ),
                    )
                )
                .order_by(AgentRun.available_at)
                .limit(1)
                .with_for_update(of=AgentRun, skip_locked=True)
            ).first()
            if row is None:
                return None
            exhausted = row.attempts >= MAX_RUN_ATTEMPTS
            if exhausted:
                connection.execute(
                    update(AgentRun)
                    .where(AgentRun.id == row.id)
                    .values(
                        status=RunStatus.FAILED,
                        finished_at=func.now(),
                        locked_until=None,
                        error_code=_INTERRUPTED,
                    )
                )
                connection.execute(
                    update(ServiceRequest)
                    .where(ServiceRequest.id == row.request_id)
                    .values(status=RequestStatus.FAILED)
                )
            else:
                connection.execute(
                    update(AgentRun)
                    .where(AgentRun.id == row.id)
                    .values(
                        status=RunStatus.RUNNING,
                        attempts=AgentRun.attempts + 1,
                        locked_until=func.now() + lease,
                        started_at=func.coalesce(AgentRun.started_at, func.now()),
                    )
                )
                # Um caso já encaminhado na tentativa anterior continua encaminhado.
                connection.execute(
                    update(ServiceRequest)
                    .where(
                        ServiceRequest.id == row.request_id,
                        ServiceRequest.status == RequestStatus.RECEIVED,
                    )
                    .values(status=RequestStatus.PROCESSING)
                )
                return RunContext(
                    customer_id=row.customer_id,
                    request_id=row.request_id,
                    run_id=row.id,
                    message=row.message,
                )


def process_next_run(
    engine: Engine, provider: LLMProvider, *, limits: AgentLimits | None = None
) -> AgentResult | None:
    """Devolve o resultado, ou `None` se a fila estava vazia. Um defeito numa execução não derruba o
    worker. No log entra só o tipo da exceção: a mensagem dela pode repetir dado do cliente."""
    context = claim_next_run(engine)
    if context is None:
        return None
    try:
        return run_agent(engine, provider, context, limits=limits)
    except RunNoLongerOurs:
        logger.warning("execução %s assumida por outro worker", context.run_id)
        return AgentResult(RunStatus.RUNNING, None, None, None)
    except Exception as error:
        logger.error("execução %s interrompida: %s", context.run_id, type(error).__name__)
    try:
        fail_run(engine, context, _INTERNAL_ERROR, Telemetry())
    except (RunNoLongerOurs, SQLAlchemyError) as error:
        # Sem banco não há como registrar. O prazo devolve a execução à fila.
        logger.error("execução %s sem registro: %s", context.run_id, type(error).__name__)
    return AgentResult(RunStatus.FAILED, None, None, _INTERNAL_ERROR)


def run_forever(
    engine: Engine,
    provider: LLMProvider,
    *,
    should_stop: Callable[[], bool] = lambda: False,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    try:
        provider.warm_up()
    except LLMError as error:
        # Não impede de subir: o modelo pode voltar, e cada execução trata a própria falha.
        logger.warning("aquecimento falhou: %s", error.code)
    while not should_stop():
        try:
            processed = process_next_run(engine, provider)
        except SQLAlchemyError as error:
            logger.error("banco indisponível: %s", type(error).__name__)
            processed = None
        if processed is None:
            sleep(_POLL_SECONDS)


def main() -> None:  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    settings = WorkerSettings()
    with OllamaProvider.from_settings(settings) as provider:
        run_forever(build_engine(settings), provider)


if __name__ == "__main__":  # pragma: no cover
    main()
