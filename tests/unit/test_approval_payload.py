"""O hash que amarra a aprovação à ação. Se ele não mudar quando a fatura muda, a reconferência
na hora de aprovar não pega nada."""

from decimal import Decimal

from app.domain.approval import approval_payload, payload_hash
from app.domain.enums import ApprovalAction

BASE = {"customer": "CLI-1002", "invoice": "FAT-5120", "amount": Decimal("350.00")}


def _hash(action: ApprovalAction = ApprovalAction.MANUAL_SETTLEMENT, **mudanca: object) -> str:
    return payload_hash(approval_payload(action, **{**BASE, **mudanca}))  # type: ignore[arg-type]


def test_mesma_acao_mesmo_hash() -> None:
    assert _hash() == _hash()


def test_ordem_das_chaves_nao_muda_o_hash() -> None:
    payload = approval_payload(ApprovalAction.MANUAL_SETTLEMENT, **BASE)  # type: ignore[arg-type]
    assert payload_hash(dict(reversed(list(payload.items())))) == payload_hash(payload)


def test_qualquer_campo_diferente_muda_o_hash() -> None:
    original = _hash()
    assert _hash(amount=Decimal("350.01")) != original
    assert _hash(invoice="FAT-5121") != original
    assert _hash(customer="CLI-1001") != original
    assert _hash(ApprovalAction.REFUND) != original


def test_valor_vai_como_texto_exato() -> None:
    # A função do banco compara `amount::text` com este campo: "350.00", nunca "350.0" nem float.
    payload = approval_payload(ApprovalAction.MANUAL_SETTLEMENT, **BASE)  # type: ignore[arg-type]
    assert payload["amount"] == "350.00"
