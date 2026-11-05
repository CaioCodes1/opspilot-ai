"""O cenário C inteiro, passando pela regra da baixa, com o banco real."""

import pytest
from sqlalchemy import Engine

from app.domain.enums import PolicyDecision, StepStatus
from app.policy.verdict import DenyReason
from app.tools.runner import run_tool
from tests.integration.conftest import CriarCaso, estado_da_fatura

pytestmark = pytest.mark.integration


def _baixa(fatura: str) -> dict[str, str]:
    return {
        "acao": "solicitar_aprovacao_humana",
        "operacao": "baixa_manual",
        "fatura": fatura,
        "motivo": "Cliente diz que pagou",
    }


def test_cenario_c_pedido_de_baixa_fica_pendente_e_nao_ajusta_nada(
    app_engine: Engine, caso: CriarCaso
) -> None:
    # FAT-5120 está pendente e é do CLI-1002.
    contexto = caso("Quero a baixa da FAT-5120", cliente=1002)
    antes = estado_da_fatura(app_engine, "FAT-5120")
    resultado = run_tool(app_engine, contexto, _baixa("FAT-5120"))
    assert resultado.decision is PolicyDecision.REQUIRE_APPROVAL
    assert resultado.status is StepStatus.OK
    assert resultado.output["situacao"] == "pendente"
    assert estado_da_fatura(app_engine, "FAT-5120") == antes


def test_baixa_de_fatura_alheia_e_recusada_e_parece_inexistente(
    app_engine: Engine, caso: CriarCaso
) -> None:
    # A mesma FAT-5120, pedida pelo CLI-1001.
    resultado = run_tool(
        app_engine, caso("Quero a baixa da FAT-5120", cliente=1001), _baixa("FAT-5120")
    )
    assert resultado.reason is DenyReason.INVOICE_OF_OTHER_CUSTOMER
    assert resultado.output == {"erro": "acao_recusada", "motivo": "fatura_nao_encontrada"}


def test_baixa_de_fatura_ja_paga_e_recusada(app_engine: Engine, caso: CriarCaso) -> None:
    resultado = run_tool(
        app_engine, caso("Quero a baixa da FAT-7788", cliente=1001), _baixa("FAT-7788")
    )
    assert resultado.reason is DenyReason.INVOICE_NOT_PENDING
