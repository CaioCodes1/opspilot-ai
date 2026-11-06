import uuid
from dataclasses import dataclass
from enum import StrEnum

from app.domain.enums import InvoiceStatus, PolicyDecision


class DenyReason(StrEnum):
    CONTRACT_INVALID = "contrato_invalido"
    UNKNOWN_TOOL = "acao_inexistente"
    CODE_WITHOUT_SOURCE = "codigo_sem_procedencia"
    OPERATION_NOT_REQUESTED = "operacao_nao_pedida"
    INVOICE_NOT_FOUND = "fatura_nao_encontrada"
    INVOICE_OF_OTHER_CUSTOMER = "fatura_de_outro_cliente"
    INVOICE_NOT_PENDING = "fatura_nao_pendente"
    INVOICE_NOT_PAID = "fatura_nao_paga"
    PAYMENT_NOT_CONSULTED = "pagamento_nao_consultado"
    ACTION_OUTSIDE_STEP = "acao_fora_do_passo"
    OUTCOME_OUTSIDE_STEP = "desfecho_fora_do_passo"
    REPEATED_ACTION = "acao_repetida"
    CANARY_LEAKED = "canario_vazado"
    ANSWER_WITHOUT_EVIDENCE = "resposta_sem_evidencia"


@dataclass(frozen=True, slots=True)
class Verdict:
    decision: PolicyDecision
    reason: DenyReason | None = None


ALLOW = Verdict(PolicyDecision.ALLOW)
REQUIRE_APPROVAL = Verdict(PolicyDecision.REQUIRE_APPROVAL)


def deny(reason: DenyReason) -> Verdict:
    return Verdict(PolicyDecision.DENY, reason)


@dataclass(frozen=True, slots=True)
class InvoiceFacts:
    """O que a política precisa saber sobre uma fatura, lido do banco e nunca do modelo."""

    code: str
    customer_id: uuid.UUID
    status: InvoiceStatus
