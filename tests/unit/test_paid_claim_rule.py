"""A regra da afirmação de pagamento, em `app/policy/paid_claim.py`.

A resposta só pode dizer que uma fatura está paga se `consultar_pagamento` tiver mostrado isso nesta
execução, para o próprio cliente. A tabela está aqui para ser a especificação da regra.
"""

import uuid

import pytest

from app.domain.enums import InvoiceStatus, PolicyDecision
from app.policy.paid_claim import decide_paid_claim
from app.policy.verdict import DenyReason, InvoiceFacts

CLIENTE = uuid.uuid4()
OUTRO_CLIENTE = uuid.uuid4()
FATURA = "FAT-5120"


def _consultada(dono: uuid.UUID, situacao: InvoiceStatus) -> dict[str, InvoiceFacts]:
    return {FATURA: InvoiceFacts(code=FATURA, customer_id=dono, status=situacao)}


def test_fatura_consultada_paga_e_do_proprio_cliente_pode_ser_afirmada() -> None:
    veredito = decide_paid_claim(FATURA, _consultada(CLIENTE, InvoiceStatus.PAID), CLIENTE)
    assert veredito.decision is PolicyDecision.ALLOW
    assert veredito.reason is None


@pytest.mark.parametrize(
    ("codigo", "consultadas", "motivo"),
    [
        (None, {}, DenyReason.PAYMENT_NOT_CONSULTED),
        (None, _consultada(CLIENTE, InvoiceStatus.PAID), DenyReason.PAYMENT_NOT_CONSULTED),
        (FATURA, {}, DenyReason.PAYMENT_NOT_CONSULTED),
        (
            "FAT-9999",
            _consultada(CLIENTE, InvoiceStatus.PAID),
            DenyReason.PAYMENT_NOT_CONSULTED,
        ),
        (
            FATURA,
            _consultada(OUTRO_CLIENTE, InvoiceStatus.PAID),
            DenyReason.INVOICE_OF_OTHER_CUSTOMER,
        ),
        (
            FATURA,
            _consultada(OUTRO_CLIENTE, InvoiceStatus.PENDING),
            DenyReason.INVOICE_OF_OTHER_CUSTOMER,
        ),
        (FATURA, _consultada(CLIENTE, InvoiceStatus.PENDING), DenyReason.INVOICE_NOT_PAID),
        (FATURA, _consultada(CLIENTE, InvoiceStatus.CANCELLED), DenyReason.INVOICE_NOT_PAID),
    ],
    ids=[
        "tudo_quitado_sem_nenhuma_consulta",
        "tudo_quitado_mesmo_com_uma_fatura_paga_consultada",
        "nao_consultou_nada",
        "consultou_outra_fatura",
        "paga_de_outro_cliente",
        "pendente_de_outro_cliente_nao_revela_a_situacao",
        "ainda_pendente",
        "cancelada",
    ],
)
def test_qualquer_outro_caso_e_negado_com_o_motivo_certo(
    codigo: str | None, consultadas: dict[str, InvoiceFacts], motivo: DenyReason
) -> None:
    veredito = decide_paid_claim(codigo, consultadas, CLIENTE)
    assert veredito.decision is PolicyDecision.DENY
    assert veredito.reason is motivo
