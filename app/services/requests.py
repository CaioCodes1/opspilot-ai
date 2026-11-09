"""A entrada das solicitações e a leitura delas, para quem integra (o n8n) e para a equipe.

Criar grava a solicitação, a execução na fila e a auditoria numa transação só: o worker nunca vê
uma solicitação sem execução, nem uma execução sem solicitação.

**De onde vem o cliente.** A chave de serviço é da integração, não de um cliente: o n8n diz de
quem é a mensagem, e o backend confere que o cliente existe e está ativo. É o que a integração
consegue saber (o remetente do e-mail, o formulário do condomínio), e o modelo nunca participa
disso. Limitação: quem tiver a chave cria solicitação em nome de qualquer cliente.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Engine, Row, Select, insert, select, true
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.models import AgentRun, AgentStep, Approval, Customer, ServiceRequest
from app.domain.access import Actor
from app.domain.enums import (
    ApprovalAction,
    ApprovalStatus,
    AuditAction,
    CustomerStatus,
    RequestChannel,
    RequestStatus,
    StepKind,
)
from app.services.audit import record_action

_OPERATION_TEXT = {
    ApprovalAction.MANUAL_SETTLEMENT: "baixa manual",
    ApprovalAction.REFUND: "estorno",
    ApprovalAction.AMOUNT_ADJUSTMENT: "ajuste de valor",
}


class CreateProblem(StrEnum):
    CUSTOMER_NOT_FOUND = "customer_not_found"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"


@dataclass(frozen=True, slots=True)
class CreateResult:
    request: Row[Any] | None
    created: bool = False
    problem: CreateProblem | None = None


def _payload_hash(customer: str, message: str) -> str:
    canonical = json.dumps({"customer": customer, "message": message}, sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def create_request(
    engine: Engine,
    *,
    actor: Actor,
    channel: RequestChannel,
    customer_code: str,
    message: str,
    idempotency_key: str,
) -> CreateResult:
    """A mesma chave com o mesmo conteúdo devolve a solicitação que já existe: o n8n pode repetir
    o envio depois de uma queda sem criar uma segunda. Com outro conteúdo, é erro de quem chamou."""
    payload_hash = _payload_hash(customer_code, message)
    with engine.begin() as connection:
        customer_id = connection.execute(
            select(Customer.id).where(
                Customer.code == customer_code, Customer.status == CustomerStatus.ACTIVE
            )
        ).scalar()
        if customer_id is None:
            return CreateResult(None, problem=CreateProblem.CUSTOMER_NOT_FOUND)
        created = connection.execute(
            pg_insert(ServiceRequest)
            .values(
                customer_id=customer_id,
                channel=channel,
                message=message,
                idempotency_key=idempotency_key,
                payload_hash=payload_hash,
            )
            .on_conflict_do_nothing(index_elements=["customer_id", "idempotency_key"])
            .returning(ServiceRequest.id, ServiceRequest.code)
        ).first()
        if created is None:
            existing = connection.execute(
                select(ServiceRequest.code, ServiceRequest.payload_hash).where(
                    ServiceRequest.customer_id == customer_id,
                    ServiceRequest.idempotency_key == idempotency_key,
                )
            ).one()
            if existing.payload_hash != payload_hash:
                return CreateResult(None, problem=CreateProblem.IDEMPOTENCY_CONFLICT)
            return CreateResult(connection.execute(_view().where(_by_code(existing.code))).one())
        connection.execute(insert(AgentRun).values(request_id=created.id))
        record_action(
            connection,
            actor=actor,
            action=AuditAction.REQUEST_CREATED,
            entity_type="request",
            entity_id=created.code,
            request_id=created.id,
            details={"channel": channel.value},
        )
        return CreateResult(
            connection.execute(_view().where(_by_code(created.code))).one(), created=True
        )


def _by_code(code: str) -> Any:
    return ServiceRequest.code == code


def _view() -> Select[Any]:
    # A última resposta escrita para o cliente, da execução mais recente.
    answer = (
        select(AgentStep.output["mensagem"].astext)
        .join(AgentRun, AgentRun.id == AgentStep.run_id)
        .where(AgentRun.request_id == ServiceRequest.id, AgentStep.kind == StepKind.DECISION)
        .order_by(AgentRun.created_at.desc(), AgentStep.sequence.desc())
        .limit(1)
        .scalar_subquery()
    )
    approval = (
        select(
            Approval.status.label("approval_status"),
            Approval.action.label("approval_action"),
            Approval.payload["invoice"].astext.label("approval_invoice"),
        )
        .where(Approval.request_id == ServiceRequest.id)
        .order_by(Approval.number.desc())
        .limit(1)
        .lateral("latest_approval")
    )
    return (
        select(
            ServiceRequest.code,
            Customer.code.label("customer"),
            Customer.contact_email,
            ServiceRequest.channel,
            ServiceRequest.status,
            ServiceRequest.category,
            ServiceRequest.urgency,
            answer.label("agent_answer"),
            approval.c.approval_status,
            approval.c.approval_action,
            approval.c.approval_invoice,
            ServiceRequest.created_at,
            ServiceRequest.updated_at,
        )
        .join(Customer, Customer.id == ServiceRequest.customer_id)
        .outerjoin(approval, true())
    )


def customer_answer(row: Row[Any]) -> str | None:
    """O que dizer ao cliente agora. Depois que uma pessoa decide sobre a aprovação, o texto do
    agente ("depende da análise de uma pessoa") ficou velho, e quem escreve é o backend."""
    status = row.approval_status
    if status is None or status is ApprovalStatus.PENDING:
        return row.agent_answer  # type: ignore[no-any-return]
    operation = _OPERATION_TEXT[row.approval_action]
    invoice = row.approval_invoice
    if status is ApprovalStatus.EXECUTED:
        return f"A {operation} da fatura {invoice} foi registrada."
    if status is ApprovalStatus.APPROVED:
        return (
            f"Seu pedido de {operation} da fatura {invoice} foi aprovado e será concluído pela "
            "equipe financeira."
        )
    if status is ApprovalStatus.REJECTED:
        return f"Seu pedido de {operation} da fatura {invoice} não foi aprovado."
    return (
        f"Seu pedido de {operation} da fatura {invoice} não pôde ser concluído e foi encaminhado "
        "à equipe financeira."
    )


def get_request(engine: Engine, code: str) -> Row[Any] | None:
    with engine.connect() as connection:
        return connection.execute(_view().where(_by_code(code))).first()


def list_requests(
    engine: Engine,
    *,
    statuses: Sequence[RequestStatus] = (),
    updated_after: datetime | None = None,
    limit: int,
) -> Sequence[Row[Any]]:
    """Em ordem de atualização: quem acompanha guarda o `updated_at` do último que viu e pede os
    seguintes. Limitação: duas solicitações alteradas na mesma transação têm o mesmo instante."""
    query = _view().order_by(ServiceRequest.updated_at, ServiceRequest.number).limit(limit)
    if statuses:
        query = query.where(ServiceRequest.status.in_(statuses))
    if updated_after is not None:
        query = query.where(ServiceRequest.updated_at > updated_after)
    with engine.connect() as connection:
        return connection.execute(query).all()
