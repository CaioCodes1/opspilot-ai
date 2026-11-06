"""O que o laço grava. Cada função abre e fecha a própria transação curta: nenhuma fica aberta
enquanto o modelo pensa (invariante 4)."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, func, insert, select, update

from app.agent.classification import Classification
from app.db.models import AgentRun, AgentStep, ServiceRequest
from app.domain.enums import (
    PolicyDecision,
    RequestStatus,
    RunOutcome,
    RunStatus,
    StepKind,
    StepStatus,
)
from app.tools.context import RunContext
from app.tools.contracts import RegistrarDecisao
from app.tools.writes import registrar_decisao

_REQUEST_STATUS = {
    RunOutcome.RESOLVED: RequestStatus.RESOLVED,
    RunOutcome.AWAITING_INFO: RequestStatus.AWAITING_INFO,
    RunOutcome.ESCALATED: RequestStatus.ESCALATED,
    RunOutcome.AWAITING_APPROVAL: RequestStatus.AWAITING_APPROVAL,
    RunOutcome.BLOCKED: RequestStatus.BLOCKED,
}
_DECISION = {
    RunOutcome.RESOLVED: "responder_cliente",
    RunOutcome.AWAITING_INFO: "pedir_informacao",
    RunOutcome.ESCALATED: "encaminhar",
    RunOutcome.AWAITING_APPROVAL: "encaminhar",
    RunOutcome.BLOCKED: "recusar",
}


class RunNoLongerOurs(Exception):
    """Outro worker assumiu a execução, porque o prazo deste venceu. Nada foi gravado."""


@dataclass(slots=True)
class Telemetry:
    model: str | None = None
    prompt_version: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def add(self, model: str, input_tokens: int, output_tokens: int) -> None:
        self.model = model
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens


class StepLog:
    """A sequência continua de onde parou: uma execução retomada não reescreve o que já aconteceu,
    porque `agent_steps` só cresce."""

    def __init__(self, engine: Engine, context: RunContext) -> None:
        self._engine = engine
        self._run_id = context.run_id
        with engine.connect() as connection:
            last = connection.execute(
                select(func.max(AgentStep.sequence)).where(AgentStep.run_id == context.run_id)
            ).scalar()
        self._sequence = last or 0

    def record(
        self,
        kind: StepKind,
        status: StepStatus,
        *,
        tool: str | None = None,
        input_data: dict[str, Any] | None = None,
        output: dict[str, Any] | None = None,
        decision: PolicyDecision | None = None,
        error_code: str | None = None,
        duration_ms: int | None = None,
    ) -> None:
        self._sequence += 1
        with self._engine.begin() as connection:
            connection.execute(
                insert(AgentStep).values(
                    run_id=self._run_id,
                    sequence=self._sequence,
                    kind=kind,
                    tool_name=tool,
                    input=input_data or {},
                    output=output,
                    policy_decision=decision,
                    status=status,
                    error_code=error_code,
                    duration_ms=duration_ms,
                )
            )


def save_classification(
    engine: Engine, context: RunContext, classification: Classification
) -> None:
    with engine.begin() as connection:
        connection.execute(
            update(ServiceRequest)
            .where(ServiceRequest.id == context.request_id)
            .values(category=classification.category, urgency=classification.urgency)
        )


def _close_run(
    connection: Any,
    context: RunContext,
    status: RunStatus,
    outcome: RunOutcome | None,
    telemetry: Telemetry,
    error_code: str | None,
) -> None:
    closed = connection.execute(
        update(AgentRun)
        .where(AgentRun.id == context.run_id, AgentRun.status == RunStatus.RUNNING)
        .values(
            status=status,
            outcome=outcome,
            finished_at=func.now(),
            locked_until=None,
            model=telemetry.model,
            prompt_version=telemetry.prompt_version,
            input_tokens=telemetry.input_tokens,
            output_tokens=telemetry.output_tokens,
            error_code=error_code,
        )
        .returning(AgentRun.id)
    ).first()
    if closed is None:
        raise RunNoLongerOurs


def finish_run(
    engine: Engine,
    context: RunContext,
    outcome: RunOutcome,
    telemetry: Telemetry,
    *,
    stop_code: str | None = None,
) -> None:
    """Desfecho, situação da solicitação e auditoria entram juntos, ou nenhum entra."""
    with engine.begin() as connection:
        _close_run(connection, context, RunStatus.COMPLETED, outcome, telemetry, stop_code)
        connection.execute(
            update(ServiceRequest)
            .where(ServiceRequest.id == context.request_id)
            .values(status=_REQUEST_STATUS[outcome])
        )
        registrar_decisao(
            connection,
            context,
            RegistrarDecisao.model_validate(
                {"acao": "registrar_decisao", "decisao": _DECISION[outcome]}
            ),
        )


def fail_run(engine: Engine, context: RunContext, error_code: str, telemetry: Telemetry) -> None:
    """A falha aparece como falha: nunca como `resolved`, nem como encaminhamento que não houve."""
    with engine.begin() as connection:
        _close_run(connection, context, RunStatus.FAILED, None, telemetry, error_code)
        connection.execute(
            update(ServiceRequest)
            .where(ServiceRequest.id == context.request_id)
            .values(status=RequestStatus.FAILED)
        )
