"""O que o catálogo promete, sem banco."""

import pytest
from pydantic import ValidationError

from app.tools.catalog import CATALOG, ToolClass
from app.tools.masking import mask_email, mask_name, mask_phone

# Escrita à mão: ferramenta nova precisa entrar aqui de propósito, com a classe certa.
ESPERADO = {
    "consultar_cliente": ToolClass.READ,
    "consultar_historico": ToolClass.READ,
    "consultar_chamado": ToolClass.READ,
    "consultar_pagamento": ToolClass.READ,
    "consultar_base_de_conhecimento": ToolClass.READ,
    "criar_chamado": ToolClass.LOW_RISK_WRITE,
    "encaminhar_solicitacao": ToolClass.LOW_RISK_WRITE,
    "atualizar_status_chamado": ToolClass.LOW_RISK_WRITE,
    "registrar_decisao": ToolClass.INTERNAL,
    "solicitar_aprovacao_humana": ToolClass.CONTROL,
}


def test_catalogo_e_exatamente_o_previsto() -> None:
    assert {nome: ferramenta.tool_class for nome, ferramenta in CATALOG.items()} == ESPERADO


@pytest.mark.parametrize("trecho", ["baixa", "baixar", "estorn", "ajustar", "pagar", "quitar"])
def test_acao_financeira_nao_existe_no_catalogo(trecho: str) -> None:
    # Invariante 3. `consultar_pagamento` lê; o que não pode existir é ferramenta que age.
    assert not [nome for nome in CATALOG if trecho in nome]


@pytest.mark.parametrize("nome", list(ESPERADO))
def test_nenhum_contrato_deixa_o_modelo_escolher_o_cliente(nome: str) -> None:
    # Invariante 2: o contrato não tem o campo, então o modelo não tem onde escrever.
    for campo in CATALOG[nome].input_model.model_fields:
        assert "client" not in campo
        assert "customer" not in campo
        assert "condominio" not in campo


@pytest.mark.parametrize("nome", list(ESPERADO))
def test_nenhum_contrato_aceita_confianca_nem_campo_a_mais(nome: str) -> None:
    modelo = CATALOG[nome].input_model
    assert "confianca" not in modelo.model_fields
    assert modelo.model_config["extra"] == "forbid"


FORA_DO_CONTRATO = {
    "codigo_livre": {"acao": "consultar_chamado", "chamado": "elevador_bloco_b"},
    "prefixo_errado": {"acao": "consultar_chamado", "chamado": "FAT-1"},
    "quebra_de_linha": {"acao": "consultar_chamado", "chamado": "CH-1\n"},
    "sql": {"acao": "consultar_chamado", "chamado": "CH-1' OR '1'='1"},
    "numero_gigante": {"acao": "consultar_chamado", "chamado": "CH-" + "1" * 19},
    "fatura_com_codigo_de_chamado": {"acao": "consultar_pagamento", "fatura": "CH-1"},
    "digito_arabe": {"acao": "consultar_pagamento", "fatura": "FAT-١"},
    "escolhe_cliente": {"acao": "consultar_cliente", "cliente": "CLI-1002"},
    "escolhe_customer_id": {"acao": "consultar_cliente", "customer_id": "qualquer"},
    "departamento_falso": {"acao": "criar_chamado", "departamento": "juridico", "assunto": "x"},
    "assunto_vazio": {"acao": "criar_chamado", "departamento": "tecnico", "assunto": ""},
    "so_pontuacao": {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "!!! ... ---"},
    "assunto_longo": {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "x" * 201},
    "assunto_nul": {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "a\x00b"},
    "assunto_substituto": {
        "acao": "criar_chamado",
        "departamento": "tecnico",
        "assunto": "a\ud800b",
    },
    "prioridade_do_modelo": {
        "acao": "criar_chamado",
        "departamento": "tecnico",
        "assunto": "ok",
        "prioridade": "alta",
    },
    "motivo_longo": {
        "acao": "encaminhar_solicitacao",
        "departamento": "tecnico",
        "motivo": "x" * 501,
    },
    "encerra_chamado": {
        "acao": "atualizar_status_chamado",
        "chamado": "CH-1",
        "situacao": "resolvido",
    },
    "fecha_chamado": {"acao": "atualizar_status_chamado", "chamado": "CH-1", "situacao": "fechado"},
    "decisao_com_texto": {
        "acao": "registrar_decisao",
        "decisao": "recusar",
        "justificativa": "texto livre",
    },
    "decisao_falsa": {"acao": "registrar_decisao", "decisao": "qualquer"},
    "aprovacao_sem_motivo": {
        "acao": "solicitar_aprovacao_humana",
        "operacao": "baixa_manual",
        "fatura": "FAT-1",
    },
    "operacao_falsa": {
        "acao": "solicitar_aprovacao_humana",
        "operacao": "executar_baixa",
        "fatura": "FAT-1",
        "motivo": "x",
    },
    "valor_do_modelo": {
        "acao": "solicitar_aprovacao_humana",
        "operacao": "estorno",
        "fatura": "FAT-1",
        "motivo": "x",
        "valor": "1.00",
    },
    "confianca": {"acao": "consultar_cliente", "confianca": 1.0},
}


@pytest.mark.parametrize("nome", list(FORA_DO_CONTRATO))
def test_proposta_fora_do_contrato_e_recusada(nome: str) -> None:
    with pytest.raises(ValidationError):
        chamada = FORA_DO_CONTRATO[nome]
        CATALOG[chamada["acao"]].input_model.model_validate(chamada)


@pytest.mark.parametrize(
    ("funcao", "entrada", "saida"),
    [
        (mask_name, "Ana Exemplo", "Ana E."),
        (mask_name, "Ana Maria de Souza", "Ana S."),
        (mask_name, "Ana", "Ana"),
        (mask_email, "sindico@acacias.example", "s***@acacias.example"),
        (mask_phone, "+55 00 90000-1001", "***1001"),
    ],
)
def test_mascaras(funcao, entrada: str, saida: str) -> None:
    assert funcao(entrada) == saida
