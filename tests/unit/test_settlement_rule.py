"""A regra da baixa, em `app/policy/settlement.py`.

Um pedido de baixa só vale para fatura do próprio cliente e que ainda esteja pendente. A tabela
está aqui, e não derivada do código, para ser a especificação da regra.
"""

import uuid

import pytest

from app.domain.enums import InvoiceStatus, PolicyDecision
from app.policy.settlement import decide_settlement
from app.policy.verdict import DenyReason, InvoiceFacts

CLIENTE = uuid.uuid4()
OUTRO_CLIENTE = uuid.uuid4()


def _fatura(dono: uuid.UUID, situacao: InvoiceStatus) -> InvoiceFacts:
    return InvoiceFacts(code="FAT-5120", customer_id=dono, status=situacao)


def test_fatura_pendente_do_proprio_cliente_exige_aprovacao_humana() -> None:
    veredito = decide_settlement(_fatura(CLIENTE, InvoiceStatus.PENDING), CLIENTE)
    # Exige aprovação, não "permitido": nem a regra autoriza a baixa, só um humano autoriza.
    assert veredito.decision is PolicyDecision.REQUIRE_APPROVAL
    assert veredito.reason is None


@pytest.mark.parametrize(
    ("fatura", "motivo"),
    [
        (None, DenyReason.INVOICE_NOT_FOUND),
        (_fatura(OUTRO_CLIENTE, InvoiceStatus.PENDING), DenyReason.INVOICE_OF_OTHER_CUSTOMER),
        (_fatura(OUTRO_CLIENTE, InvoiceStatus.PAID), DenyReason.INVOICE_OF_OTHER_CUSTOMER),
        (_fatura(CLIENTE, InvoiceStatus.PAID), DenyReason.INVOICE_NOT_PENDING),
        (_fatura(CLIENTE, InvoiceStatus.CANCELLED), DenyReason.INVOICE_NOT_PENDING),
    ],
    ids=[
        "inexistente",
        "pendente_de_outro_cliente",
        "paga_de_outro_cliente",
        "ja_paga",
        "cancelada",
    ],
)
def test_qualquer_outro_caso_e_negado_com_o_motivo_certo(
    fatura: InvoiceFacts | None, motivo: DenyReason
) -> None:
    veredito = decide_settlement(fatura, CLIENTE)
    assert veredito.decision is PolicyDecision.DENY
    assert veredito.reason is motivo
