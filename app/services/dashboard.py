"""Os indicadores do dashboard. Cada número é uma consulta ao banco, feita na hora: nenhum é
guardado, estimado ou escrito à mão.

Cada bloco filtra pela própria data de criação a partir de `since`: solicitações pela delas,
aprovações pela delas, execuções pela delas e recusas pelo momento em que aconteceram. Sem `since`,
conta tudo.

O que não está aqui, de propósito: "encaminhamentos indevidos". O banco sabe que um caso foi
encaminhado, não se devia ter sido. Isso só a avaliação com gabarito mede (etapa 12).
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Connection, Engine, exists, extract, func, select

from app.db.models import ActionHistory, AgentRun, Approval, Department, ServiceRequest
from app.domain.enums import (
    ApprovalStatus,
    AuditAction,
    DepartmentCode,
    RequestChannel,
    RequestStatus,
    RunStatus,
)

# Já tiveram um desfecho. `received` e `processing` ainda estão com o agente.
FINISHED = (
    RequestStatus.RESOLVED,
    RequestStatus.AWAITING_INFO,
    RequestStatus.ESCALATED,
    RequestStatus.AWAITING_APPROVAL,
    RequestStatus.BLOCKED,
    RequestStatus.FAILED,
)


@dataclass(frozen=True, slots=True)
class RunTimes:
    completed: int
    failed: int
    duration_p50_s: float | None
    duration_p95_s: float | None
    avg_tokens: float | None


@dataclass(frozen=True, slots=True)
class Indicators:
    generated_at: datetime
    since: datetime | None
    requests_by_status: dict[str, int]
    requests_by_channel: dict[str, int]
    finished: int
    resolved_without_human: int
    escalated_by_department: dict[str, int]
    approvals_by_status: dict[str, int]
    runs: RunTimes
    policy_denials: dict[str, int]


def _all_zero(enum: type[StrEnum]) -> dict[str, int]:
    """Toda categoria aparece, mesmo com zero: sem a barra, o gráfico não diz se é zero ou se
    falta."""
    return {member.value: 0 for member in enum}


def _counts(connection: Connection, column: Any, *where: Any) -> dict[str, int]:
    rows = connection.execute(select(column, func.count()).where(*where).group_by(column)).all()
    return {str(getattr(key, "value", key)): count for key, count in rows}


def _since(column: Any, since: datetime | None) -> list[Any]:
    return [] if since is None else [column >= since]


def _runs(connection: Connection, since: datetime | None) -> RunTimes:
    seconds = extract("epoch", AgentRun.finished_at - AgentRun.started_at)
    finished_here = [AgentRun.finished_at.is_not(None), *_since(AgentRun.created_at, since)]
    row = connection.execute(
        select(
            func.count().filter(AgentRun.status == RunStatus.COMPLETED),
            func.count().filter(AgentRun.status == RunStatus.FAILED),
            func.percentile_cont(0.5).within_group(seconds),
            func.percentile_cont(0.95).within_group(seconds),
            func.avg(AgentRun.input_tokens + AgentRun.output_tokens),
        ).where(*finished_here, AgentRun.started_at.is_not(None))
    ).one()
    return RunTimes(
        completed=row[0],
        failed=row[1],
        duration_p50_s=None if row[2] is None else round(float(row[2]), 2),
        duration_p95_s=None if row[3] is None else round(float(row[3]), 2),
        avg_tokens=None if row[4] is None else round(float(row[4]), 1),
    )


def indicators(engine: Engine, since: datetime | None = None) -> Indicators:
    with engine.connect() as connection:
        request_window = _since(ServiceRequest.created_at, since)
        by_status = _all_zero(RequestStatus) | _counts(
            connection, ServiceRequest.status, *request_window
        )
        by_channel = _all_zero(RequestChannel) | _counts(
            connection, ServiceRequest.channel, *request_window
        )
        # Resolvido sem pessoa: nenhuma aprovação pedida. Encaminhado nem entra, porque já é pessoa.
        without_human = connection.execute(
            select(func.count()).where(
                ServiceRequest.status == RequestStatus.RESOLVED,
                ~exists().where(Approval.request_id == ServiceRequest.id),
                *request_window,
            )
        ).scalar_one()
        escalated = _all_zero(DepartmentCode) | _counts(
            connection,
            Department.code,
            Department.id == ServiceRequest.department_id,
            ServiceRequest.status == RequestStatus.ESCALATED,
            *request_window,
        )
        approvals = _all_zero(ApprovalStatus) | _counts(
            connection, Approval.status, *_since(Approval.created_at, since)
        )
        denials = _counts(
            connection,
            ActionHistory.details["reason"].astext,
            ActionHistory.action == AuditAction.TOOL_DENIED.value,
            *_since(ActionHistory.occurred_at, since),
        )
        now = connection.execute(select(func.now())).scalar_one()
        return Indicators(
            generated_at=now,
            since=since,
            requests_by_status=by_status,
            requests_by_channel=by_channel,
            finished=sum(by_status[status.value] for status in FINISHED),
            resolved_without_human=without_human,
            escalated_by_department=escalated,
            approvals_by_status=approvals,
            runs=_runs(connection, since),
            policy_denials=denials,
        )
