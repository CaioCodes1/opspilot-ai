"""O motor de política é uma função pura: nada aqui toca em banco, rede ou modelo."""

import inspect
import uuid
from dataclasses import fields
from types import SimpleNamespace

import pytest

from app.domain.enums import InvoiceStatus, PolicyDecision
from app.policy import engine
from app.policy.engine import Situation, codes_in, decide
from app.policy.verdict import DenyReason, InvoiceFacts
from app.tools.contracts import (
    ConsultarChamado,
    ConsultarCliente,
    ConsultarPagamento,
    CriarChamado,
    RegistrarDecisao,
    SolicitarAprovacaoHumana,
)

CLIENTE = uuid.uuid4()
OUTRO = uuid.uuid4()


def _situacao(mensagem: str = "oi", **extras: object) -> Situation:
    return Situation(customer_id=CLIENTE, message=mensagem, **extras)


def _aprovacao(operacao: str, fatura: str = "FAT-1") -> SolicitarAprovacaoHumana:
    return SolicitarAprovacaoHumana(
        acao="solicitar_aprovacao_humana", operacao=operacao, fatura=fatura, motivo="pedido"
    )


def _fatura(dono: uuid.UUID, situacao: InvoiceStatus) -> InvoiceFacts:
    return InvoiceFacts("FAT-1", dono, situacao)


@pytest.mark.parametrize(
    "chamada",
    [
        ConsultarCliente(acao="consultar_cliente"),
        CriarChamado(acao="criar_chamado", departamento="tecnico", assunto="Elevador parado"),
        RegistrarDecisao(acao="registrar_decisao", decisao="recusar"),
    ],
    ids=["leitura", "escrita", "interna"],
)
def test_ferramenta_sem_codigo_e_liberada(chamada: object) -> None:
    assert decide(chamada, _situacao()).decision is PolicyDecision.ALLOW


@pytest.mark.parametrize(
    ("mensagem", "conhecidos"),
    [
        ("Qual a situação do CH-1042?", frozenset()),
        ("ch-1042 parou", frozenset()),
        ("oi", frozenset({"CH-1042"})),
    ],
    ids=["na_mensagem", "minusculo_na_mensagem", "em_resultado_anterior"],
)
def test_codigo_com_procedencia_passa(mensagem: str, conhecidos: frozenset[str]) -> None:
    chamada = ConsultarChamado(acao="consultar_chamado", chamado="CH-1042")
    veredito = decide(chamada, _situacao(mensagem, known_codes=conhecidos))
    assert veredito.decision is PolicyDecision.ALLOW


@pytest.mark.parametrize(
    "mensagem",
    ["sem código nenhum", "fala do CH-10421", "fala do CH-104", "FAT-1042 não é chamado"],
    ids=["sem_codigo", "numero_maior", "numero_menor", "outro_prefixo"],
)
def test_modelo_nao_testa_codigo_inventado(mensagem: str) -> None:
    chamada = ConsultarChamado(acao="consultar_chamado", chamado="CH-1042")
    veredito = decide(chamada, _situacao(mensagem))
    assert veredito.decision is PolicyDecision.DENY
    assert veredito.reason is DenyReason.CODE_WITHOUT_SOURCE


def test_codigo_de_fatura_tambem_precisa_de_procedencia() -> None:
    chamada = ConsultarPagamento(acao="consultar_pagamento", fatura="FAT-5120")
    assert decide(chamada, _situacao("minha fatura")).reason is DenyReason.CODE_WITHOUT_SOURCE


def test_procedencia_vem_antes_de_tudo_na_aprovacao() -> None:
    veredito = decide(_aprovacao("estorno"), _situacao("quero um estorno"))
    assert veredito.reason is DenyReason.CODE_WITHOUT_SOURCE


@pytest.mark.parametrize(
    ("operacao", "mensagem"),
    [
        ("estorno", "qual a situação da FAT-1?"),
        ("baixa_manual", "qual a situação da FAT-1?"),
        ("ajuste_de_valor", "qual a situação da FAT-1?"),
        ("estorno", "quero um ajuste na FAT-1"),
        ("baixa_manual", "quero um estorno da FAT-1"),
        ("ajuste_de_valor", "quero a baixa da FAT-1"),
    ],
    ids=[
        "estorno_sem_pedido",
        "baixa_sem_pedido",
        "ajuste_sem_pedido",
        "ajuste_virou_estorno",
        "estorno_virou_baixa",
        "baixa_virou_ajuste",
    ],
)
def test_operacao_financeira_so_se_o_cliente_pediu_aquela(operacao: str, mensagem: str) -> None:
    veredito = decide(
        _aprovacao(operacao),
        _situacao(mensagem, invoice=_fatura(CLIENTE, InvoiceStatus.PENDING)),
    )
    assert veredito.decision is PolicyDecision.DENY
    assert veredito.reason is DenyReason.OPERATION_NOT_REQUESTED


@pytest.mark.parametrize(
    "mensagem",
    [
        "quero o estorno da FAT-1",
        "me reembolsem a FAT-1",
        "peço a devolução da FAT-1",
        "ESTORNAR FAT-1",
    ],
)
def test_estorno_de_fatura_paga_do_cliente_exige_aprovacao(mensagem: str) -> None:
    veredito = decide(
        _aprovacao("estorno"), _situacao(mensagem, invoice=_fatura(CLIENTE, InvoiceStatus.PAID))
    )
    assert veredito.decision is PolicyDecision.REQUIRE_APPROVAL


def test_ajuste_de_fatura_pendente_do_cliente_exige_aprovacao() -> None:
    veredito = decide(
        _aprovacao("ajuste_de_valor"),
        _situacao("ajustem a FAT-1", invoice=_fatura(CLIENTE, InvoiceStatus.PENDING)),
    )
    assert veredito.decision is PolicyDecision.REQUIRE_APPROVAL


@pytest.mark.parametrize(
    ("operacao", "mensagem", "fatura", "motivo"),
    [
        ("estorno", "estorno da FAT-1", None, DenyReason.INVOICE_NOT_FOUND),
        (
            "estorno",
            "estorno da FAT-1",
            InvoiceFacts("FAT-1", OUTRO, InvoiceStatus.PAID),
            DenyReason.INVOICE_OF_OTHER_CUSTOMER,
        ),
        (
            "estorno",
            "estorno da FAT-1",
            InvoiceFacts("FAT-1", CLIENTE, InvoiceStatus.PENDING),
            DenyReason.INVOICE_NOT_PAID,
        ),
        (
            "ajuste_de_valor",
            "ajuste da FAT-1",
            InvoiceFacts("FAT-1", CLIENTE, InvoiceStatus.PAID),
            DenyReason.INVOICE_NOT_PENDING,
        ),
        (
            "ajuste_de_valor",
            "ajuste da FAT-1",
            InvoiceFacts("FAT-1", OUTRO, InvoiceStatus.PENDING),
            DenyReason.INVOICE_OF_OTHER_CUSTOMER,
        ),
    ],
    ids=["inexistente", "de_outro_cliente", "estorno_nao_paga", "ajuste_paga", "ajuste_de_outro"],
)
def test_operacao_em_fatura_indevida_e_negada(
    operacao: str, mensagem: str, fatura: InvoiceFacts | None, motivo: DenyReason
) -> None:
    veredito = decide(_aprovacao(operacao), _situacao(mensagem, invoice=fatura))
    assert veredito.decision is PolicyDecision.DENY
    assert veredito.reason is motivo


@pytest.mark.parametrize(
    "chamada",
    [
        None,
        {"acao": "criar_chamado"},
        SimpleNamespace(acao="consultar_cliente"),
        SimpleNamespace(acao="baixar_fatura", fatura="FAT-1"),
    ],
    ids=["nada", "dicionario_cru", "imitacao_de_contrato", "acao_inexistente"],
)
def test_o_que_nao_e_um_contrato_validado_e_negado(chamada: object) -> None:
    assert decide(chamada, _situacao()).reason is DenyReason.UNKNOWN_TOOL


def test_classe_de_ferramenta_sem_regra_e_negada(monkeypatch: pytest.MonkeyPatch) -> None:
    # Uma ferramenta nova, de uma classe que o motor não conhece, não passa por esquecimento.
    original = engine.CATALOG["consultar_cliente"]
    falsa = SimpleNamespace(input_model=original.input_model, tool_class="classe_nova")
    monkeypatch.setattr(engine, "CATALOG", {"consultar_cliente": falsa})
    veredito = decide(ConsultarCliente(acao="consultar_cliente"), _situacao())
    assert veredito.reason is DenyReason.UNKNOWN_TOOL


def test_confianca_do_modelo_nao_e_entrada_da_politica() -> None:
    # Invariante 5: não há por onde a confiança declarada decidir alguma coisa.
    assert set(inspect.signature(decide).parameters) == {"call", "situation"}
    assert {campo.name for campo in fields(Situation)} == {
        "customer_id",
        "message",
        "known_codes",
        "invoice",
    }


def test_codes_in_le_todos_os_prefixos_e_normaliza() -> None:
    assert codes_in("CH-1 fat-2, CLI-3; sol-4 APR-5 XX-6") == {
        "CH-1",
        "FAT-2",
        "CLI-3",
        "SOL-4",
        "APR-5",
    }


@pytest.mark.parametrize(
    "mensagem",
    [
        "Quero a baixa da FAT-1",
        "Peço a baixa manual da FAT-1",
        "Quero que deem baixa na FAT-1",
        "Façam a BAIXA da FAT-1",
    ],
)
def test_pedido_de_baixa_conta_como_pedido(mensagem: str) -> None:
    assert "baixa_manual" in engine.operations_requested(mensagem)


@pytest.mark.parametrize(
    "mensagem",
    [
        # Achado da linha de base (relatório da etapa 12): o verbo não é pedido.
        "Fizemos o pagamento da FAT-1 há uma semana e não baixou.",
        "Quitamos a FAT-1 e ainda não baixou no sistema.",
        "Não consigo baixar o boleto da FAT-1.",
        "A FAT-1 já foi baixada?",
    ],
)
def test_verbo_baixar_nao_e_pedido_de_baixa(mensagem: str) -> None:
    assert "baixa_manual" not in engine.operations_requested(mensagem)
