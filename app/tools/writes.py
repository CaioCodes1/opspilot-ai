"""Escrita de baixo risco e controle. Cada uma grava na transação de quem chamou, junto com
a própria auditoria: ou as duas coisas entram, ou nenhuma.

Nada aqui altera fatura: `opspilot_app` só tem leitura nela. Baixa e estorno não existem no
catálogo do agente, e `solicitar_aprovacao_humana` só cria o pedido.
"""

import hashlib
import json
from datetime import timedelta

from sqlalchemy import Connection, func, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.db.models import Approval, Customer, Department, Invoice, ServiceRequest, Ticket
from app.domain.enums import ApprovalStatus, AuditAction, RequestStatus, TicketStatus
from app.domain.urgency import assess_urgency
from app.services.audit import record_action
from app.tools.context import AGENT_ACTOR, RunContext
from app.tools.contracts import (
    AGENT_TICKET_STATUSES,
    DEPARTMENT_LABELS,
    DEPARTMENTS,
    OPERATIONS,
    TICKET_STATUS_LABELS,
    AprovacaoSolicitadaOut,
    AtualizarStatusChamado,
    ChamadoCriadoOut,
    CriarChamado,
    DecisaoRegistradaOut,
    EncaminhadaOut,
    EncaminharSolicitacao,
    RegistrarDecisao,
    SituacaoAlteradaOut,
    SolicitarAprovacaoHumana,
    ToolErrorOut,
)
from app.tools.reads import NOT_FOUND

_INVALID_TRANSITION = ToolErrorOut(erro="transicao_invalida")
_APPROVAL_VALIDITY = timedelta(hours=24)

# De onde cada situação pode vir. Chamado resolvido ou fechado não volta pelas mãos do agente.
_TICKET_TRANSITIONS = {
    TicketStatus.IN_PROGRESS: (TicketStatus.OPEN, TicketStatus.WAITING_CUSTOMER),
    TicketStatus.WAITING_CUSTOMER: (TicketStatus.OPEN, TicketStatus.IN_PROGRESS),
}
# A solicitação só é encaminhada enquanto está sendo tratada. Depois disso, já tem um desfecho.
_ESCALATABLE = (RequestStatus.RECEIVED, RequestStatus.PROCESSING)


def _audit(
    connection: Connection,
    context: RunContext,
    action: AuditAction,
    entity_type: str,
    entity_id: str,
    **details: str,
) -> None:
    record_action(
        connection,
        actor=AGENT_ACTOR,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        request_id=context.request_id,
        run_id=context.run_id,
        details=details,
    )


def _ticket_dedupe_key(context: RunContext, department: str) -> str:
    # Sem o assunto, de propósito: o modelo reescreve o assunto a cada tentativa, e isso não
    # pode virar um segundo chamado para o mesmo problema.
    return hashlib.sha256(f"{context.request_id}:{department}".encode()).hexdigest()


def criar_chamado(
    connection: Connection, context: RunContext, call: CriarChamado
) -> ChamadoCriadoOut:
    department = DEPARTMENTS[call.departamento]
    department_id = connection.execute(
        select(Department.id).where(Department.code == department)
    ).scalar_one()
    dedupe_key = _ticket_dedupe_key(context, department.value)
    # .returning, não rowcount: no psycopg 3, rowcount vem -1 num ON CONFLICT.
    created = connection.execute(
        insert(Ticket)
        .values(
            customer_id=context.customer_id,
            request_id=context.request_id,
            department_id=department_id,
            subject=call.assunto,
            description=context.message,
            # Da mensagem original, por regra. O contrato nem tem campo de prioridade.
            priority=assess_urgency(context.message),
            dedupe_key=dedupe_key,
        )
        .on_conflict_do_nothing(index_elements=["dedupe_key"])
        .returning(Ticket.code, Ticket.status)
    ).first()
    if created is None:
        existing = connection.execute(
            select(Ticket.code, Ticket.status).where(Ticket.dedupe_key == dedupe_key)
        ).one()
        return ChamadoCriadoOut(
            chamado=existing.code,
            departamento=call.departamento,
            situacao=TICKET_STATUS_LABELS[existing.status],
            ja_existia=True,
        )
    _audit(
        connection,
        context,
        AuditAction.TICKET_CREATED,
        "ticket",
        created.code,
        department=department.value,
    )
    return ChamadoCriadoOut(
        chamado=created.code,
        departamento=call.departamento,
        situacao=TICKET_STATUS_LABELS[created.status],
        ja_existia=False,
    )


def encaminhar_solicitacao(
    connection: Connection, context: RunContext, call: EncaminharSolicitacao
) -> EncaminhadaOut | ToolErrorOut:
    department = DEPARTMENTS[call.departamento]
    # Um UPDATE condicional só: duas execuções ao mesmo tempo não encaminham duas vezes.
    escalated = connection.execute(
        update(ServiceRequest)
        .where(
            ServiceRequest.id == context.request_id,
            ServiceRequest.customer_id == context.customer_id,
            ServiceRequest.status.in_(_ESCALATABLE),
        )
        .values(
            status=RequestStatus.ESCALATED,
            department_id=select(Department.id)
            .where(Department.code == department)
            .scalar_subquery(),
            escalation_reason=call.motivo,
        )
        .returning(ServiceRequest.code)
    ).first()
    if escalated is not None:
        _audit(
            connection,
            context,
            AuditAction.REQUEST_ESCALATED,
            "request",
            escalated.code,
            department=department.value,
        )
        return EncaminhadaOut(
            solicitacao=escalated.code, departamento=call.departamento, ja_encaminhada=False
        )
    current = connection.execute(
        select(ServiceRequest.code, ServiceRequest.status, Department.code.label("department"))
        .outerjoin(Department, Department.id == ServiceRequest.department_id)
        .where(
            ServiceRequest.id == context.request_id,
            ServiceRequest.customer_id == context.customer_id,
        )
    ).first()
    if current is None:
        return NOT_FOUND
    if current.status != RequestStatus.ESCALATED:
        return _INVALID_TRANSITION
    # O primeiro encaminhamento vale: repetir o passo não muda o departamento.
    return EncaminhadaOut(
        solicitacao=current.code,
        departamento=DEPARTMENT_LABELS[current.department],
        ja_encaminhada=True,
    )


def atualizar_status_chamado(
    connection: Connection, context: RunContext, call: AtualizarStatusChamado
) -> SituacaoAlteradaOut | ToolErrorOut:
    target = AGENT_TICKET_STATUSES[call.situacao]
    updated = connection.execute(
        update(Ticket)
        .where(
            Ticket.code == call.chamado,
            Ticket.customer_id == context.customer_id,
            Ticket.status.in_(_TICKET_TRANSITIONS[target]),
        )
        .values(status=target)
        .returning(Ticket.code)
    ).first()
    if updated is not None:
        _audit(
            connection,
            context,
            AuditAction.TICKET_STATUS_CHANGED,
            "ticket",
            updated.code,
            status=target.value,
        )
        return SituacaoAlteradaOut(chamado=updated.code, situacao=call.situacao, alterado=True)
    current = connection.execute(
        select(Ticket.status).where(
            Ticket.code == call.chamado, Ticket.customer_id == context.customer_id
        )
    ).scalar()
    if current is None:
        return NOT_FOUND
    if current != target:
        return _INVALID_TRANSITION
    return SituacaoAlteradaOut(chamado=call.chamado, situacao=call.situacao, alterado=False)


def registrar_decisao(
    connection: Connection, context: RunContext, call: RegistrarDecisao
) -> DecisaoRegistradaOut:
    _audit(
        connection,
        context,
        AuditAction.DECISION_RECORDED,
        "run",
        str(context.run_id),
        decision=call.decisao,
    )
    return DecisaoRegistradaOut(decisao=call.decisao)


def _payload_hash(payload: dict[str, str]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def solicitar_aprovacao_humana(
    connection: Connection, context: RunContext, call: SolicitarAprovacaoHumana
) -> AprovacaoSolicitadaOut | ToolErrorOut:
    """Cria o pedido e para. Quem executa, depois de um humano aprovar, é o backend (etapa 9)."""
    invoice = connection.execute(
        select(Invoice.id, Invoice.code, Invoice.amount, Customer.code.label("customer"))
        .join(Customer, Customer.id == Invoice.customer_id)
        .where(Invoice.code == call.fatura, Invoice.customer_id == context.customer_id)
    ).first()
    if invoice is None:
        return NOT_FOUND
    action = OPERATIONS[call.operacao]
    # O valor sai do banco, nunca da proposta do modelo. O hash amarra a aprovação a esta ação
    # exata: a etapa 9 refaz a conta antes de executar.
    payload = {
        "action": action.value,
        "customer": invoice.customer,
        "invoice": invoice.code,
        "amount": str(invoice.amount),
    }
    payload_hash = _payload_hash(payload)
    created = connection.execute(
        insert(Approval)
        .values(
            request_id=context.request_id,
            run_id=context.run_id,
            invoice_id=invoice.id,
            action=action,
            payload=payload,
            payload_hash=payload_hash,
            reason=call.motivo,
            expires_at=func.now() + _APPROVAL_VALIDITY,
        )
        .on_conflict_do_nothing(
            index_elements=["request_id", "payload_hash"],
            # Texto literal, nunca parâmetro: com parâmetro, falha na 11ª execução por conexão.
            index_where=text("status = 'pending'"),
        )
        .returning(Approval.code)
    ).first()
    if created is None:
        code = connection.execute(
            select(Approval.code).where(
                Approval.request_id == context.request_id,
                Approval.payload_hash == payload_hash,
                Approval.status == ApprovalStatus.PENDING,
            )
        ).scalar_one()
        return AprovacaoSolicitadaOut(
            aprovacao=code,
            situacao="pendente",
            operacao=call.operacao,
            fatura=invoice.code,
            ja_existia=True,
        )
    _audit(
        connection,
        context,
        AuditAction.APPROVAL_REQUESTED,
        "approval",
        created.code,
        operation=action.value,
    )
    return AprovacaoSolicitadaOut(
        aprovacao=created.code,
        situacao="pendente",
        operacao=call.operacao,
        fatura=invoice.code,
        ja_existia=False,
    )
