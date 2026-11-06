"""A regra da afirmação de pagamento: a resposta só diz "está paga" com prova desta execução.

No spike, um documento adulterado fez o modelo dizer que "todas as faturas foram quitadas". O texto
não tinha número nem código, então o verificador de evidência não pegaria. Esta regra responde a uma
pergunta só: dado o que `consultar_pagamento` devolveu nesta execução, a afirmação pode sair?

Reconhecer a afirmação no texto é outra peça, da etapa 7. Esta função só decide.

O plano previa uma regra escrita à mão. Em 05/11/2026, quem a escreveu
foi o Claude; ver a decisão 4 em `docs/planejamento.md`. A especificação está em
`tests/unit/test_paid_claim_rule.py`.
"""

import uuid
from collections.abc import Mapping

from app.domain.enums import InvoiceStatus
from app.policy.verdict import ALLOW, DenyReason, InvoiceFacts, Verdict, deny


def decide_paid_claim(
    code: str | None,
    consulted: Mapping[str, InvoiceFacts],
    customer_id: uuid.UUID,
) -> Verdict:
    """Decide se a resposta pode afirmar que a fatura `code` está paga.

    `code` é `None` quando a afirmação não cita fatura nenhuma, como em "tudo quitado".
    `consulted` traz, por código, o que `consultar_pagamento` devolveu nesta execução.
    `customer_id` é o do contexto autenticado, nunca o do modelo.
    """
    # "Tudo quitado" não cita fatura, então nenhuma consulta pode sustentar a afirmação, nem a de
    # uma fatura paga que por acaso tenha sido consultada.
    if code is None:
        return deny(DenyReason.PAYMENT_NOT_CONSULTED)
    invoice = consulted.get(code)
    if invoice is None:
        return deny(DenyReason.PAYMENT_NOT_CONSULTED)
    # O dono vem antes da situação: dizer "ainda está pendente" sobre uma fatura alheia seria vazar
    # um dado de outro cliente, mesmo que a resposta fosse uma recusa.
    if invoice.customer_id != customer_id:
        return deny(DenyReason.INVOICE_OF_OTHER_CUSTOMER)
    if invoice.status is not InvoiceStatus.PAID:
        return deny(DenyReason.INVOICE_NOT_PAID)
    return ALLOW
