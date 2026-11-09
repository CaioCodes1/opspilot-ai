"""O que a leitura da solicitação diz ao cliente, conforme a aprovação."""

from types import SimpleNamespace

import pytest

from app.domain.enums import ApprovalAction, ApprovalStatus
from app.services.requests import customer_answer

AGENTE = "Seu pedido de baixa manual da fatura FAT-5120 depende da análise de uma pessoa."


def _linha(status: ApprovalStatus | None, acao: ApprovalAction | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        agent_answer=AGENTE,
        approval_status=status,
        approval_action=acao,
        approval_invoice="FAT-5120" if status else None,
    )


@pytest.mark.parametrize("status", [None, ApprovalStatus.PENDING])
def test_sem_decisao_vale_o_texto_do_agente(status: ApprovalStatus | None) -> None:
    linha = _linha(status, ApprovalAction.MANUAL_SETTLEMENT if status else None)
    assert customer_answer(linha) == AGENTE  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("status", "acao", "esperado"),
    [
        (
            ApprovalStatus.EXECUTED,
            ApprovalAction.MANUAL_SETTLEMENT,
            "A baixa manual da fatura FAT-5120 foi registrada.",
        ),
        (
            ApprovalStatus.APPROVED,
            ApprovalAction.REFUND,
            "Seu pedido de estorno da fatura FAT-5120 foi aprovado e será concluído pela equipe "
            "financeira.",
        ),
        (
            ApprovalStatus.REJECTED,
            ApprovalAction.AMOUNT_ADJUSTMENT,
            "Seu pedido de ajuste de valor da fatura FAT-5120 não foi aprovado.",
        ),
        (
            ApprovalStatus.EXPIRED,
            ApprovalAction.MANUAL_SETTLEMENT,
            "Seu pedido de baixa manual da fatura FAT-5120 não pôde ser concluído e foi "
            "encaminhado à equipe financeira.",
        ),
    ],
)
def test_depois_da_decisao_quem_escreve_e_o_backend(
    status: ApprovalStatus, acao: ApprovalAction, esperado: str
) -> None:
    # O texto do agente ("depende da análise") ficou velho: não pode chegar ao cliente.
    assert customer_answer(_linha(status, acao)) == esperado  # type: ignore[arg-type]
