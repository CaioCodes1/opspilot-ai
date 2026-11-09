"""A decisão humana sobre um pedido do agente, e a execução que vem dela.

Cada decisão é uma transação só, com o pedido travado (`FOR UPDATE`). Duas decisões ao mesmo
tempo sobre o mesmo pedido acontecem uma depois da outra, e a segunda encontra o pedido já
decidido: um clique duplo, ou dois aprovadores, executam a baixa uma vez.

Aprovar reconfere tudo, porque o pedido pode ter sido feito há horas: o prazo, o hash da ação
refeito com a fatura como ela está agora, e a regra da fatura. Recusar não reconfere nada, porque
recusar nunca é perigoso.

Só a baixa é executada aqui, e pela função `execute_settlement` do banco: a aplicação não tem
permissão para alterar fatura. Estorno e ajuste ficam aprovados e seguem para o financeiro, porque
estorno devolve dinheiro por um banco que este sistema não tem, e ajuste precisa de um valor novo
que o pedido não traz.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, cast

from sqlalchemy import Connection, Engine, Row, Select, func, select, update

from app.db.models import Approval, Customer, Department, Invoice, ServiceRequest, User
from app.domain.access import Actor
from app.domain.approval import approval_payload, payload_hash
from app.domain.enums import (
    ApprovalAction,
    ApprovalStatus,
    AuditAction,
    DepartmentCode,
    PolicyDecision,
    RequestStatus,
    UserRole,
)
from app.policy.engine import invoice_allows
from app.policy.verdict import InvoiceFacts
from app.services.audit import record_action
from app.tools.contracts import OPERATIONS

_LABELS = {action: label for label, action in OPERATIONS.items()}
_OPERATION_TEXT = {
    ApprovalAction.REFUND: "O estorno",
    ApprovalAction.AMOUNT_ADJUSTMENT: "O ajuste de valor",
}
_TIMED_OUT = "prazo_vencido"


class Problem(StrEnum):
    NOT_FOUND = "not_found"
    ALREADY_DECIDED = "already_decided"
    EXPIRED = "expired"
    APPROVER_INVALID = "approver_invalid"


@dataclass(frozen=True, slots=True)
class DecisionResult:
    """`approval` é o pedido como ficou, inclusive quando a decisão não pôde valer."""

    approval: Row[Any] | None
    problem: Problem | None = None


def _view() -> Select[Any]:
    return (
        select(
            Approval.code,
            ServiceRequest.code.label("request"),
            Approval.action,
            Approval.payload,
            Approval.status,
            Approval.reason,
            Approval.expires_at,
            Approval.decided_at,
            User.code.label("decided_by"),
            Approval.decision_note,
            Approval.executed_at,
            Approval.created_at,
        )
        .join(ServiceRequest, ServiceRequest.id == Approval.request_id)
        .outerjoin(User, User.id == Approval.decided_by_id)
    )


def list_approvals(engine: Engine, status: ApprovalStatus | None = None) -> Sequence[Row[Any]]:
    query = _view().order_by(Approval.number)
    if status is not None:
        query = query.where(Approval.status == status)
    with engine.connect() as connection:
        return connection.execute(query).all()


def get_approval(engine: Engine, code: str) -> Row[Any] | None:
    with engine.connect() as connection:
        return connection.execute(_view().where(Approval.code == code)).first()


def _approver_id(connection: Connection, actor: Actor) -> uuid.UUID | None:
    """Reconfere o papel na transação da decisão: o token pode ser de antes de uma mudança."""
    return connection.execute(
        select(User.id).where(
            User.code == actor.id,
            User.is_active,
            User.role == UserRole.FINANCIAL_APPROVER,
        )
    ).scalar()


def _lock(connection: Connection, code: str) -> Row[Any] | None:
    # Sem o cast, o mypy guarda o tipo exato de cada coluna e recusa `Row[Any]`.
    query = cast(
        Select[Any],
        select(
            Approval.id,
            Approval.code,
            Approval.request_id,
            Approval.run_id,
            Approval.invoice_id,
            Approval.action,
            Approval.payload_hash,
            Approval.status,
            (Approval.expires_at <= func.now()).label("timed_out"),
        )
        .where(Approval.code == code)
        .with_for_update(),
    )
    return connection.execute(query).first()


def _stale_reason(connection: Connection, approval: Row[Any]) -> str | None:
    """Por que a aprovação não vale mais, ou `None` se ainda vale."""
    if approval.timed_out:
        return _TIMED_OUT
    invoice = connection.execute(
        select(
            Invoice.code,
            Invoice.amount,
            Invoice.status,
            Invoice.customer_id,
            Customer.code.label("customer"),
        )
        .join(Customer, Customer.id == Invoice.customer_id)
        .where(Invoice.id == approval.invoice_id)
    ).first()
    requester = connection.execute(
        select(ServiceRequest.customer_id).where(ServiceRequest.id == approval.request_id)
    ).scalar_one()
    if invoice is None:
        return "fatura_nao_encontrada"
    current = approval_payload(
        approval.action, customer=invoice.customer, invoice=invoice.code, amount=invoice.amount
    )
    if payload_hash(current) != approval.payload_hash:
        return "fatura_alterada"
    verdict = invoice_allows(
        _LABELS[approval.action],
        InvoiceFacts(code=invoice.code, customer_id=invoice.customer_id, status=invoice.status),
        requester,
    )
    if verdict.decision is not PolicyDecision.REQUIRE_APPROVAL:
        return verdict.reason.value if verdict.reason else "fatura_alterada"
    return None


def _audit(
    connection: Connection,
    actor: Actor,
    approval: Row[Any],
    action: AuditAction,
    *,
    entity_type: str = "approval",
    entity_id: str | None = None,
    **details: str,
) -> None:
    record_action(
        connection,
        actor=actor,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id or approval.code,
        request_id=approval.request_id,
        run_id=approval.run_id,
        details=details,
    )


def _close_request(
    connection: Connection,
    approval: Row[Any],
    status: RequestStatus,
    *,
    note_for_staff: str | None = None,
) -> None:
    """Só mexe na solicitação que está esperando esta decisão: outra situação foi dada por alguém
    depois, e vale mais que esta."""
    values: dict[str, Any] = {"status": status}
    if status is RequestStatus.ESCALATED:
        values["department_id"] = (
            select(Department.id)
            .where(Department.code == DepartmentCode.FINANCIAL)
            .scalar_subquery()
        )
        values["escalation_reason"] = note_for_staff
    connection.execute(
        update(ServiceRequest)
        .where(
            ServiceRequest.id == approval.request_id,
            ServiceRequest.status == RequestStatus.AWAITING_APPROVAL,
        )
        .values(**values)
    )


def _expire(connection: Connection, actor: Actor, approval: Row[Any], reason: str) -> None:
    connection.execute(
        update(Approval)
        .where(Approval.id == approval.id)
        .values(status=ApprovalStatus.EXPIRED, decided_at=func.now())
    )
    _audit(connection, actor, approval, AuditAction.APPROVAL_EXPIRED, reason=reason)
    _close_request(
        connection,
        approval,
        RequestStatus.ESCALATED,
        note_for_staff=(
            f"A aprovação {approval.code} perdeu a validade ({reason}). "
            "Nada foi executado; o pedido precisa ser refeito ou tratado por uma pessoa."
        ),
    )


def _approve(
    connection: Connection,
    actor: Actor,
    approval: Row[Any],
    approver_id: uuid.UUID,
    note: str | None,
) -> Problem | None:
    connection.execute(
        update(Approval)
        .where(Approval.id == approval.id)
        .values(
            status=ApprovalStatus.APPROVED,
            decided_at=func.now(),
            decided_by_id=approver_id,
            decision_note=note,
        )
    )
    operation = _LABELS[approval.action]
    if approval.action is not ApprovalAction.MANUAL_SETTLEMENT:
        _audit(connection, actor, approval, AuditAction.APPROVAL_APPROVED, operation=operation)
        _close_request(
            connection,
            approval,
            RequestStatus.ESCALATED,
            note_for_staff=(
                f"A aprovação {approval.code} foi concedida. "
                f"{_OPERATION_TEXT[approval.action]} é feito fora do sistema."
            ),
        )
        return None
    settled = connection.execute(select(func.execute_settlement(approval.id))).scalar()
    if settled is None:
        # Outra aprovação da mesma fatura foi executada entre a conferência e aqui.
        _expire(connection, actor, approval, "fatura_alterada")
        return Problem.EXPIRED
    _audit(connection, actor, approval, AuditAction.APPROVAL_APPROVED, operation=operation)
    _audit(
        connection,
        actor,
        approval,
        AuditAction.INVOICE_SETTLED,
        entity_type="invoice",
        entity_id=settled,
        operation=operation,
    )
    _close_request(connection, approval, RequestStatus.RESOLVED)
    return None


def _reject(
    connection: Connection,
    actor: Actor,
    approval: Row[Any],
    approver_id: uuid.UUID,
    note: str,
) -> None:
    connection.execute(
        update(Approval)
        .where(Approval.id == approval.id)
        .values(
            status=ApprovalStatus.REJECTED,
            decided_at=func.now(),
            decided_by_id=approver_id,
            decision_note=note,
        )
    )
    _audit(
        connection,
        actor,
        approval,
        AuditAction.APPROVAL_REJECTED,
        operation=_LABELS[approval.action],
    )
    _close_request(connection, approval, RequestStatus.RESOLVED)


def decide(
    engine: Engine, *, actor: Actor, code: str, approve: bool, note: str | None
) -> DecisionResult:
    with engine.begin() as connection:
        approver_id = _approver_id(connection, actor)
        if approver_id is None:
            return DecisionResult(None, Problem.APPROVER_INVALID)
        approval = _lock(connection, code)
        if approval is None:
            return DecisionResult(None, Problem.NOT_FOUND)
        problem: Problem | None = None
        if approval.status is not ApprovalStatus.PENDING:
            problem = Problem.ALREADY_DECIDED
        elif not approve:
            _reject(connection, actor, approval, approver_id, note or "")
        elif (reason := _stale_reason(connection, approval)) is not None:
            _expire(connection, actor, approval, reason)
            problem = Problem.EXPIRED
        else:
            problem = _approve(connection, actor, approval, approver_id, note)
        current = connection.execute(_view().where(Approval.code == code)).one()
        return DecisionResult(current, problem)
