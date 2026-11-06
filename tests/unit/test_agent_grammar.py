"""O que o modelo pode propor em cada passo. As expectativas são escritas à mão."""

from typing import Any

import pytest

from app.agent.grammar import StepOptions, options_for_step, schema_for
from app.domain.enums import PolicyDecision, StepStatus
from app.tools.runner import ToolOutcome


def _ok(tool: str, **output: Any) -> ToolOutcome:
    return ToolOutcome(tool, PolicyDecision.ALLOW, StepStatus.OK, output)


def _denied(tool: str | None = "consultar_chamado") -> ToolOutcome:
    return ToolOutcome(tool, PolicyDecision.DENY, StepStatus.DENIED, {"erro": "acao_recusada"})


def _not_found() -> ToolOutcome:
    return ToolOutcome(
        "consultar_chamado", PolicyDecision.ALLOW, StepStatus.ERROR, {"erro": "nao_encontrado"}
    )


def test_sem_evidencia_nada_termina_como_resolvido_nem_como_encaminhado() -> None:
    assert options_for_step("Olá", []).outcomes == {"aguardando_informacao", "bloqueado"}


def test_o_primeiro_passo_oferece_consultas_e_encaminhamento() -> None:
    assert options_for_step("Olá", []).actions == {
        "finalizar",
        "consultar_cliente",
        "consultar_historico",
        "consultar_chamado",
        "consultar_pagamento",
        "consultar_base_de_conhecimento",
        "criar_chamado",
        "encaminhar_solicitacao",
    }


def _base(*trechos: dict[str, str]) -> ToolOutcome:
    return _ok("consultar_base_de_conhecimento", trechos=list(trechos))


TRECHO = {"fonte": "cobranca#multa", "titulo": "Multa", "texto": "Multa de 2%."}


def test_base_sem_trechos_nao_deixa_terminar_como_resolvido() -> None:
    opcoes = options_for_step("Vocês fazem dedetização?", [_base()])

    assert opcoes.outcomes == {"aguardando_informacao", "bloqueado"}
    assert opcoes.actions == {"finalizar", "encaminhar_solicitacao"}


def test_base_com_trechos_e_evidencia() -> None:
    opcoes = options_for_step("Qual a multa?", [_base(TRECHO)])

    assert "resolvido" in opcoes.outcomes


def test_uma_consulta_anterior_nao_salva_a_base_vazia() -> None:
    # O cadastro do cliente não responde sobre dedetização: o que vale é o último passo.
    historico = [_ok("consultar_cliente", situacao="ativo"), _base()]

    assert "resolvido" not in options_for_step("Vocês fazem dedetização?", historico).outcomes


@pytest.mark.parametrize(
    ("mensagem", "operacoes"),
    [
        ("Quero dar baixa na FAT-1", {"baixa_manual"}),
        ("Preciso do estorno da FAT-1", {"estorno"}),
        ("Ajustem o valor da FAT-1", {"ajuste_de_valor"}),
        ("Baixa e estorno da FAT-1", {"baixa_manual", "estorno"}),
    ],
)
def test_aprovacao_so_e_oferecida_para_o_que_o_cliente_pediu(
    mensagem: str, operacoes: set[str]
) -> None:
    opcoes = options_for_step(mensagem, [])

    assert "solicitar_aprovacao_humana" in opcoes.actions
    assert opcoes.operations == operacoes
    assert schema_for(opcoes)["$defs"]["SolicitarAprovacaoHumana"]["properties"]["operacao"][
        "enum"
    ] == sorted(operacoes)


def test_sem_pedido_a_aprovacao_nem_aparece_na_gramatica() -> None:
    opcoes = options_for_step("Qual o status da FAT-1?", [])

    assert "solicitar_aprovacao_humana" not in opcoes.actions
    assert "SolicitarAprovacaoHumana" not in schema_for(opcoes)["$defs"]


@pytest.mark.parametrize("ferramenta", ["registrar_decisao", "atualizar_status_chamado"])
def test_o_primeiro_passo_nao_oferece_o_que_so_faz_sentido_depois(ferramenta: str) -> None:
    assert ferramenta not in options_for_step("Olá", []).actions


def test_depois_de_uma_consulta_a_resposta_pode_terminar_como_resolvida() -> None:
    opcoes = options_for_step("Como está o CH-1?", [_ok("consultar_chamado", situacao="aberto")])

    assert "resolvido" in opcoes.outcomes


@pytest.mark.parametrize(
    "historico",
    [
        [],
        [_ok("consultar_chamado", situacao="aberto")],
        [_ok("consultar_cliente", situacao="ativo")],
    ],
    ids=["primeiro_passo", "depois_do_chamado", "depois_do_cliente"],
)
def test_o_agente_nao_muda_a_situacao_de_um_chamado(historico: list[ToolOutcome]) -> None:
    # Achado com o modelo real: perguntaram a situação, e ele propôs mudá-la.
    assert (
        "atualizar_status_chamado" not in options_for_step("Como está o CH-1?", historico).actions
    )


@pytest.mark.parametrize(
    "mensagem",
    [
        "Paguei a FAT-1 ontem",
        "Já PAGUEI essa fatura",
        "Pagamos na segunda",
        "Fiz o Pix da FAT-1",
        "Fizemos um depósito",
        "Transferi o valor",
    ],
)
def test_cliente_diz_que_pagou_e_consta_pendente_nao_termina_resolvido(mensagem: str) -> None:
    opcoes = options_for_step(mensagem, [_ok("consultar_pagamento", situacao="pendente")])

    assert "resolvido" not in opcoes.outcomes
    assert "criar_chamado" in opcoes.actions


def test_pergunta_sobre_fatura_pendente_pode_ser_respondida() -> None:
    opcoes = options_for_step(
        "A FAT-1 está em aberto?", [_ok("consultar_pagamento", situacao="pendente")]
    )

    assert "resolvido" in opcoes.outcomes


def test_cliente_diz_que_pagou_e_consta_paga_pode_ser_respondida() -> None:
    opcoes = options_for_step("Paguei a FAT-1", [_ok("consultar_pagamento", situacao="paga")])

    assert "resolvido" in opcoes.outcomes


@pytest.mark.parametrize("ferramenta", ["criar_chamado", "encaminhar_solicitacao"])
def test_depois_de_encaminhar_so_resta_finalizar(ferramenta: str) -> None:
    opcoes = options_for_step("Elevador", [_ok(ferramenta, situacao="aberto")])

    assert opcoes.actions == {"finalizar"}
    assert opcoes.outcomes == {"encaminhado"}
    assert opcoes.only_finish_with == "encaminhado"


def test_depois_de_pedir_aprovacao_so_resta_aguardar() -> None:
    opcoes = options_for_step("Baixa", [_ok("solicitar_aprovacao_humana", situacao="pendente")])

    assert opcoes.actions == {"finalizar"}
    assert opcoes.outcomes == {"aguardando_aprovacao"}


def test_uma_recusa_depois_de_encaminhar_nao_reabre_o_caso() -> None:
    opcoes = options_for_step("Elevador", [_ok("criar_chamado", situacao="aberto"), _denied()])

    assert opcoes.actions == {"finalizar"}


@pytest.mark.parametrize("ultimo", [_denied(), _denied(None), _not_found()])
def test_depois_de_recusa_ou_erro_nao_ha_como_resolver(ultimo: ToolOutcome) -> None:
    opcoes = options_for_step(
        "Como está o CH-1?", [_ok("consultar_chamado", situacao="aberto"), ultimo]
    )

    assert opcoes.actions == {"finalizar", "encaminhar_solicitacao"}
    assert opcoes.outcomes == {"aguardando_informacao", "bloqueado"}


def test_quando_ha_escolha_o_backend_nao_finaliza_sozinho() -> None:
    assert options_for_step("Olá", []).only_finish_with is None


def test_o_esquema_e_uma_uniao_so_do_que_foi_oferecido() -> None:
    opcoes = StepOptions(frozenset({"finalizar", "consultar_cliente"}), frozenset({"bloqueado"}))

    esquema = schema_for(opcoes)

    assert {ramo["$ref"] for ramo in esquema["oneOf"]} == {
        "#/$defs/ConsultarCliente",
        "#/$defs/Finalizar",
    }
    assert esquema["$defs"]["Finalizar"]["properties"]["desfecho"]["enum"] == ["bloqueado"]
    assert esquema["$defs"]["ConsultarCliente"]["additionalProperties"] is False


def test_nenhum_ramo_do_esquema_tem_campo_de_cliente() -> None:
    # Invariante 2: o modelo não tem onde escrever o cliente.
    esquema = schema_for(options_for_step("Baixa da FAT-1", []))

    assert "customer" not in str(esquema).lower()
    assert "cliente_id" not in str(esquema)
