"""Ferramentas de leitura. Toda consulta de dado do cliente filtra por `context.customer_id` na
própria query. A base de conhecimento é a exceção: tem as regras da empresa, iguais para todos.

Fatura de outro cliente e fatura inexistente dão o mesmo `nao_encontrado`. Não é só uma
mensagem igual: a consulta nem enxerga a linha, então não há resposta diferente a vazar.
"""

from sqlalchemy import Connection, func, select

from app.db.models import Customer, Department, Invoice, ServiceRequest, Ticket
from app.knowledge.search import search_chunks
from app.tools.context import RunContext
from app.tools.contracts import (
    CATEGORY_LABELS,
    CUSTOMER_STATUS_LABELS,
    DEPARTMENT_LABELS,
    INVOICE_STATUS_LABELS,
    REQUEST_STATUS_LABELS,
    TICKET_STATUS_LABELS,
    URGENCY_LABELS,
    BaseDeConhecimentoOut,
    ChamadoOut,
    ClienteOut,
    ConsultarBaseDeConhecimento,
    ConsultarChamado,
    ConsultarCliente,
    ConsultarHistorico,
    ConsultarPagamento,
    HistoricoOut,
    PagamentoOut,
    SolicitacaoResumo,
    ToolErrorOut,
    TrechoOut,
)
from app.tools.masking import mask_email, mask_name, mask_phone

_HISTORY_LIMIT = 5

NOT_FOUND = ToolErrorOut(erro="nao_encontrado")


def consultar_cliente(
    connection: Connection, context: RunContext, _: ConsultarCliente
) -> ClienteOut:
    row = connection.execute(
        select(
            Customer.code,
            Customer.name,
            Customer.status,
            Customer.contact_name,
            Customer.contact_email,
            Customer.contact_phone,
        ).where(Customer.id == context.customer_id)
    ).one()
    return ClienteOut(
        cliente=row.code,
        nome=row.name,
        situacao=CUSTOMER_STATUS_LABELS[row.status],
        contato_nome=mask_name(row.contact_name),
        contato_email=mask_email(row.contact_email),
        contato_telefone=mask_phone(row.contact_phone),
    )


def consultar_historico(
    connection: Connection, context: RunContext, _: ConsultarHistorico
) -> HistoricoOut:
    rows = connection.execute(
        select(
            ServiceRequest.code,
            ServiceRequest.status,
            ServiceRequest.category,
            ServiceRequest.created_at,
        )
        .where(ServiceRequest.customer_id == context.customer_id)
        .order_by(ServiceRequest.number.desc())
        .limit(_HISTORY_LIMIT)
    ).all()
    return HistoricoOut(
        solicitacoes=[
            SolicitacaoResumo(
                solicitacao=row.code,
                situacao=REQUEST_STATUS_LABELS[row.status],
                categoria=CATEGORY_LABELS[row.category] if row.category else None,
                criada_em=row.created_at,
            )
            for row in rows
        ]
    )


def consultar_base_de_conhecimento(
    connection: Connection, context: RunContext, _: ConsultarBaseDeConhecimento
) -> BaseDeConhecimentoOut:
    if context.query_embedding is None:
        # Defeito nosso, não do modelo: quem calcula o vetor é `run_tool`, antes da transação.
        raise ValueError("a busca precisa do vetor da mensagem, calculado antes da transação")
    return BaseDeConhecimentoOut(
        trechos=[
            TrechoOut(fonte=found.source, titulo=found.title, texto=found.content)
            for found in search_chunks(connection, context.query_embedding)
        ]
    )


def consultar_chamado(
    connection: Connection, context: RunContext, call: ConsultarChamado
) -> ChamadoOut | ToolErrorOut:
    row = connection.execute(
        select(
            Ticket.code,
            Ticket.subject,
            Ticket.status,
            Ticket.priority,
            Ticket.expected_at,
            Department.code.label("department"),
        )
        .join(Department, Department.id == Ticket.department_id)
        .where(Ticket.code == call.chamado, Ticket.customer_id == context.customer_id)
    ).first()
    if row is None:
        return NOT_FOUND
    return ChamadoOut(
        chamado=row.code,
        assunto=row.subject,
        situacao=TICKET_STATUS_LABELS[row.status],
        prioridade=URGENCY_LABELS[row.priority],
        departamento=DEPARTMENT_LABELS[row.department],
        previsao=row.expected_at,
    )


def consultar_pagamento(
    connection: Connection, context: RunContext, call: ConsultarPagamento
) -> PagamentoOut | ToolErrorOut:
    row = connection.execute(
        select(
            Invoice.code,
            Invoice.description,
            Invoice.amount,
            Invoice.status,
            Invoice.due_date,
            Invoice.paid_at,
            # Vencida não é um estado guardado: sai da data, no momento da consulta.
            (Invoice.due_date < func.current_date()).label("past_due"),
        ).where(Invoice.code == call.fatura, Invoice.customer_id == context.customer_id)
    ).first()
    if row is None:
        return NOT_FOUND
    status = INVOICE_STATUS_LABELS[row.status]
    return PagamentoOut(
        fatura=row.code,
        descricao=row.description,
        valor=str(row.amount),
        situacao=status,
        vencimento=row.due_date,
        vencida=status == "pendente" and row.past_due,
        pago_em=row.paid_at,
    )
