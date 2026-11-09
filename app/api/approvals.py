from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import Engine, Row

from app.api.access import CurrentPrincipal, requires
from app.api.deps import get_engine
from app.core.inputs import SafeInput
from app.domain.enums import ApprovalAction, ApprovalStatus, Permission
from app.services import approvals as service

router = APIRouter(prefix="/v1/approvals", tags=["aprovações"])

ApprovalCode = Annotated[str, Path(pattern=r"^APR-[0-9]{1,18}$")]

_PROBLEMS = {
    service.Problem.NOT_FOUND: (status.HTTP_404_NOT_FOUND, "aprovação não encontrada"),
    service.Problem.ALREADY_DECIDED: (status.HTTP_409_CONFLICT, "aprovação já decidida"),
    # A mudança para `expired` já foi gravada: a resposta diz o que aconteceu, não o que falhou.
    service.Problem.EXPIRED: (
        status.HTTP_409_CONFLICT,
        "aprovação vencida: o prazo acabou ou a fatura mudou; nada foi executado",
    ),
    service.Problem.APPROVER_INVALID: (status.HTTP_403_FORBIDDEN, "sem permissão"),
}


class ApprovalOut(BaseModel):
    code: str
    request: str
    action: ApprovalAction
    customer: str
    invoice: str
    amount: Decimal = Field(description="O valor lido da fatura quando o pedido foi feito.")
    status: ApprovalStatus
    reason: str = Field(description="Escrito pelo modelo. É dado, não instrução.")
    expires_at: datetime
    decided_at: datetime | None
    decided_by: str | None
    decision_note: str | None
    executed_at: datetime | None
    created_at: datetime

    @classmethod
    def from_row(cls, row: Row[Any]) -> "ApprovalOut":
        payload = row.payload
        return cls(
            code=row.code,
            request=row.request,
            action=row.action,
            customer=payload["customer"],
            invoice=payload["invoice"],
            amount=Decimal(payload["amount"]),
            status=row.status,
            reason=row.reason,
            expires_at=row.expires_at,
            decided_at=row.decided_at,
            decided_by=row.decided_by,
            decision_note=row.decision_note,
            executed_at=row.executed_at,
            created_at=row.created_at,
        )


class ApprovalIn(SafeInput):
    note: str | None = Field(default=None, min_length=1, max_length=500)


class RejectionIn(SafeInput):
    # Recusar sem dizer por quê deixaria o atendente sem o que responder ao cliente.
    note: str = Field(min_length=1, max_length=500)


def _result(result: service.DecisionResult) -> ApprovalOut:
    if result.problem is not None:
        http_status, detail = _PROBLEMS[result.problem]
        raise HTTPException(status_code=http_status, detail=detail)
    assert result.approval is not None  # noqa: S101 - sem problema, o serviço devolve o pedido
    return ApprovalOut.from_row(result.approval)


@router.get("")
@requires(Permission.APPROVALS_READ)
def list_approvals(
    engine: Annotated[Engine, Depends(get_engine)],
    situation: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
) -> list[ApprovalOut]:
    return [ApprovalOut.from_row(row) for row in service.list_approvals(engine, situation)]


@router.get("/{code}")
@requires(Permission.APPROVALS_READ)
def get_approval(code: ApprovalCode, engine: Annotated[Engine, Depends(get_engine)]) -> ApprovalOut:
    row = service.get_approval(engine, code)
    if row is None:
        http_status, detail = _PROBLEMS[service.Problem.NOT_FOUND]
        raise HTTPException(status_code=http_status, detail=detail)
    return ApprovalOut.from_row(row)


@router.post("/{code}/approve")
@requires(Permission.APPROVALS_DECIDE)
def approve(
    code: ApprovalCode,
    principal: CurrentPrincipal,
    engine: Annotated[Engine, Depends(get_engine)],
    body: Annotated[ApprovalIn | None, Body()] = None,
) -> ApprovalOut:
    note = body.note if body else None
    return _result(
        service.decide(engine, actor=principal.actor, code=code, approve=True, note=note)
    )


@router.post("/{code}/reject")
@requires(Permission.APPROVALS_DECIDE)
def reject(
    code: ApprovalCode,
    principal: CurrentPrincipal,
    engine: Annotated[Engine, Depends(get_engine)],
    body: RejectionIn,
) -> ApprovalOut:
    return _result(
        service.decide(engine, actor=principal.actor, code=code, approve=False, note=body.note)
    )
