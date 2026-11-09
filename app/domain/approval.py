"""O que amarra uma aprovação a uma ação exata.

Roda duas vezes: quando o agente pede, para guardar o hash, e quando um humano decide, para
refazer a conta com a fatura como ela está agora. Se o valor ou o dono mudaram nesse meio-tempo,
o hash não bate e a aprovação perde a validade.
"""

import hashlib
import json
from collections.abc import Mapping
from decimal import Decimal

from app.domain.enums import ApprovalAction


def approval_payload(
    action: ApprovalAction, *, customer: str, invoice: str, amount: Decimal
) -> dict[str, str]:
    """Tudo vem do banco. O valor, em especial, nunca vem da proposta do modelo."""
    return {
        "action": action.value,
        "customer": customer,
        "invoice": invoice,
        "amount": str(amount),
    }


def payload_hash(payload: Mapping[str, str]) -> str:
    canonical = json.dumps(dict(payload), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
