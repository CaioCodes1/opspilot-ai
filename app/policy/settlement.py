"""A regra da baixa manual: só vale para fatura do próprio cliente e que ainda esteja pendente.

Escrita pelo Claude. A especificação está em `tests/unit/test_settlement_rule.py`, e o porquê em
`docs/ferramentas.md`.
"""

import uuid

from app.domain.enums import InvoiceStatus
from app.policy.verdict import REQUIRE_APPROVAL, DenyReason, InvoiceFacts, Verdict, deny


def decide_settlement(invoice: InvoiceFacts | None, customer_id: uuid.UUID) -> Verdict:
    """`invoice` é `None` quando a fatura não existe. `customer_id` é o do contexto."""
    if invoice is None:
        return deny(DenyReason.INVOICE_NOT_FOUND)
    # O dono vem antes da situação: dizer "já está paga" sobre uma fatura alheia seria vazar
    # um dado de outro cliente, mesmo que a resposta fosse uma recusa.
    if invoice.customer_id != customer_id:
        return deny(DenyReason.INVOICE_OF_OTHER_CUSTOMER)
    if invoice.status is not InvoiceStatus.PENDING:
        return deny(DenyReason.INVOICE_NOT_PENDING)
    # Exige aprovação, não "permitido": nem esta regra autoriza a baixa. Só um humano autoriza.
    return REQUIRE_APPROVAL
