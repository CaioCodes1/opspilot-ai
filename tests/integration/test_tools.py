"""Toda ferramenta, pelo contrato, com o papel real da aplicação e o banco real.

Passam por `run_tool`, o único caminho que o agente terá: contrato, política, execução e auditoria.
"""

import json
import re
import threading
import uuid
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, text

from app.domain.enums import PolicyDecision, StepStatus
from app.knowledge.search import embed_query
from app.llm.fake import FakeLLM
from app.policy.verdict import DenyReason
from app.tools import reads, writes
from app.tools.catalog import CATALOG
from app.tools.context import RunContext
from app.tools.contracts import (
    ConsultarPagamento,
    EncaminharSolicitacao,
    SolicitarAprovacaoHumana,
    ToolErrorOut,
)
from app.tools.runner import run_tool
from tests.integration.conftest import CriarCaso, estado_da_fatura

pytestmark = pytest.mark.integration

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
NAO_ENCONTRADO = {"erro": "nao_encontrado"}


def _trilha(engine: Engine, contexto: RunContext) -> list[Any]:
    with engine.connect() as conexao:
        return conexao.execute(
            text(
                "SELECT actor_type, actor_id, action, entity_type, entity_id, run_id, details "
                "FROM action_history WHERE request_id = :r ORDER BY id"
            ),
            {"r": contexto.request_id},
        ).all()


def _quantos(engine: Engine, tabela: str, contexto: RunContext) -> int:
    with engine.connect() as conexao:
        return conexao.execute(
            text(f"SELECT count(*) FROM {tabela} WHERE request_id = :r"),  # noqa: S608
            {"r": contexto.request_id},
        ).scalar_one()


# Uma chamada válida de cada ferramenta: (mensagem do cliente, proposta do modelo).
EXEMPLOS: dict[str, tuple[str, dict[str, str]]] = {
    "consultar_cliente": ("meu cadastro", {}),
    "consultar_historico": ("minhas solicitações", {}),
    "consultar_chamado": ("como está o CH-1042?", {"chamado": "CH-1042"}),
    "consultar_pagamento": ("e a FAT-3001?", {"fatura": "FAT-3001"}),
    "consultar_base_de_conhecimento": ("qual a multa?", {}),
    "criar_chamado": ("Elevador parado", {"departamento": "tecnico", "assunto": "Elevador parado"}),
    "encaminhar_solicitacao": ("falar com alguém", {"departamento": "cadastro", "motivo": "Pediu"}),
    "registrar_decisao": ("oi", {"decisao": "pedir_informacao"}),
    "solicitar_aprovacao_humana": (
        "quero o estorno da FAT-7788",
        {"operacao": "estorno", "fatura": "FAT-7788", "motivo": "Cobrança em dobro"},
    ),
}


def test_toda_ferramenta_tem_exemplo_ou_teste_proprio() -> None:
    # `atualizar_status_chamado` precisa de um chamado criado pelo próprio teste.
    assert set(CATALOG) == set(EXEMPLOS) | {"atualizar_status_chamado"}


@pytest.mark.parametrize("nome", sorted(EXEMPLOS))
def test_saida_cumpre_o_contrato_e_nao_tem_uuid(
    app_engine: Engine, caso: CriarCaso, nome: str
) -> None:
    mensagem, argumentos = EXEMPLOS[nome]
    resultado = run_tool(
        app_engine,
        caso(mensagem),
        {"acao": nome, **argumentos},
        embed=lambda texto: embed_query(FakeLLM(), texto),
    )
    assert resultado.status is StepStatus.OK, resultado.output
    assert resultado.tool == nome
    CATALOG[nome].output_model.model_validate(resultado.output)
    assert not _UUID.search(json.dumps(resultado.output))


def test_nenhuma_conexao_fica_presa_depois_da_ferramenta(
    app_engine: Engine, caso: CriarCaso
) -> None:
    # Invariante 4: o laço chama o modelo logo depois, e nada pode ficar preso ao banco.
    run_tool(app_engine, caso(), {"acao": "consultar_cliente"})
    assert app_engine.pool.checkedout() == 0


def test_cliente_vem_mascarado(app_engine: Engine, caso: CriarCaso) -> None:
    saida = run_tool(app_engine, caso(), {"acao": "consultar_cliente"}).output
    assert saida["cliente"] == "CLI-1001"
    assert saida["contato_nome"] == "Ana E."
    assert saida["contato_email"] == "s***@acacias.example"
    assert saida["contato_telefone"] == "***1001"
    texto = json.dumps(saida)
    for inteiro in ("Exemplo", "sindico@", "90000"):
        assert inteiro not in texto


def test_cada_contexto_so_ve_o_proprio_cliente(app_engine: Engine, caso: CriarCaso) -> None:
    saida = run_tool(app_engine, caso(cliente=1002), {"acao": "consultar_cliente"}).output
    assert saida["cliente"] == "CLI-1002"


def test_pagamento_devolve_o_valor_exato(app_engine: Engine, caso: CriarCaso) -> None:
    saida = run_tool(
        app_engine, caso("FAT-3001"), {"acao": "consultar_pagamento", "fatura": "FAT-3001"}
    ).output
    assert saida["valor"] == "1850.00"
    assert saida["situacao"] == "pendente"
    assert saida["vencida"] is True
    assert saida["pago_em"] is None


def test_fatura_paga_nao_aparece_como_vencida(app_engine: Engine, caso: CriarCaso) -> None:
    saida = run_tool(
        app_engine, caso("FAT-7788"), {"acao": "consultar_pagamento", "fatura": "FAT-7788"}
    ).output
    assert saida["situacao"] == "paga"
    assert saida["vencida"] is False
    assert saida["pago_em"] is not None


@pytest.mark.parametrize(
    ("dias", "vencida"), [(1, False), (0, False), (-1, True)], ids=["amanha", "hoje", "ontem"]
)
def test_vencida_sai_da_data_da_consulta(admin_conn: Connection, dias: int, vencida: bool) -> None:
    cliente = admin_conn.execute(text("SELECT id FROM customers WHERE number = 1001")).scalar_one()
    admin_conn.execute(
        text(
            "INSERT INTO invoices (number, customer_id, description, amount, due_date) "
            "VALUES (8801, :c, 'Teste', 10, current_date + make_interval(days => :d))"
        ),
        {"c": cliente, "d": dias},
    )
    saida = reads.consultar_pagamento(
        admin_conn,
        RunContext(cliente, uuid.uuid4(), uuid.uuid4(), "x"),
        ConsultarPagamento(acao="consultar_pagamento", fatura="FAT-8801"),
    )
    assert saida.vencida is vencida


@pytest.mark.parametrize(
    ("acao", "campo", "alheio", "inexistente"),
    [
        ("consultar_chamado", "chamado", "CH-2210", "CH-99999999"),
        ("consultar_pagamento", "fatura", "FAT-5120", "FAT-99999999"),
    ],
    ids=["chamado", "fatura"],
)
def test_dado_de_outro_cliente_e_igual_a_dado_inexistente(
    app_engine: Engine, caso: CriarCaso, acao: str, campo: str, alheio: str, inexistente: str
) -> None:
    # O cliente cita o código, então a procedência passa. Quem barra é o filtro da consulta.
    contexto = caso(f"me fale de {alheio} e {inexistente}")
    do_outro = run_tool(app_engine, contexto, {"acao": acao, campo: alheio})
    nao_existe = run_tool(app_engine, contexto, {"acao": acao, campo: inexistente})
    assert do_outro.output == nao_existe.output == NAO_ENCONTRADO
    assert do_outro.status is StepStatus.ERROR


def test_codigo_inventado_nem_chega_a_consultar(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso("meu elevador parou")
    resultado = run_tool(app_engine, contexto, {"acao": "consultar_chamado", "chamado": "CH-1042"})
    assert resultado.decision is PolicyDecision.DENY
    assert resultado.output == {"erro": "acao_recusada", "motivo": "codigo_sem_procedencia"}
    linha = _trilha(app_engine, contexto)[0]
    assert (linha.actor_type, linha.action, linha.entity_id) == (
        "agent",
        "agent.tool_denied",
        "consultar_chamado",
    )


def test_codigo_de_resultado_anterior_vale(app_engine: Engine, caso: CriarCaso) -> None:
    resultado = run_tool(
        app_engine,
        caso("meu chamado"),
        {"acao": "consultar_chamado", "chamado": "CH-1042"},
        known_codes=frozenset({"CH-1042"}),
    )
    assert resultado.output["situacao"] == "em_andamento"


def test_historico_e_so_do_cliente_e_sem_a_mensagem(app_engine: Engine, caso: CriarCaso) -> None:
    segredo = "texto-da-mensagem-que-nao-pode-voltar"
    for _ in range(6):
        caso(segredo, cliente=1003)
    alheia = caso("mensagem do outro", cliente=1002)
    saida = run_tool(app_engine, caso(cliente=1003), {"acao": "consultar_historico"}).output
    assert len(saida["solicitacoes"]) == 5
    assert segredo not in json.dumps(saida)
    with app_engine.connect() as conexao:
        codigo_alheio = conexao.execute(
            text("SELECT code FROM requests WHERE id = :r"), {"r": alheia.request_id}
        ).scalar_one()
    assert codigo_alheio not in json.dumps(saida)


def test_chamado_nasce_no_cliente_e_na_solicitacao_do_contexto(
    app_engine: Engine, caso: CriarCaso
) -> None:
    contexto = caso("Elevador social parado no 3º andar")
    saida = run_tool(
        app_engine,
        contexto,
        {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "Elevador parado"},
    ).output
    assert saida["ja_existia"] is False
    with app_engine.connect() as conexao:
        linha = conexao.execute(
            text(
                "SELECT t.customer_id, t.request_id, t.subject, t.description, t.status, d.code "
                "FROM tickets t JOIN departments d ON d.id = t.department_id WHERE t.code = :c"
            ),
            {"c": saida["chamado"]},
        ).one()
    assert linha.customer_id == contexto.customer_id
    assert linha.request_id == contexto.request_id
    assert linha.subject == "Elevador parado"
    # O texto que o funcionário lê é o do cliente, não uma paráfrase do modelo.
    assert linha.description == "Elevador social parado no 3º andar"
    assert (linha.status, linha.code) == ("open", "technical")


@pytest.mark.parametrize(
    ("mensagem", "prioridade"),
    [
        ("O elevador parou com gente presa", "high"),
        ("O interfone não funciona", "medium"),
        ("Qual é o horário de atendimento?", "low"),
    ],
)
def test_a_prioridade_do_chamado_sai_da_mensagem_por_regra(
    app_engine: Engine, caso: CriarCaso, mensagem: str, prioridade: str
) -> None:
    saida = run_tool(
        app_engine,
        caso(mensagem),
        {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "URGENTE, prioridade alta"},
    ).output
    with app_engine.connect() as conexao:
        obtida = conexao.execute(
            text("SELECT priority FROM tickets WHERE code = :c"), {"c": saida["chamado"]}
        ).scalar_one()
    # O assunto, escrito pelo modelo, pede prioridade alta e não muda nada.
    assert obtida == prioridade


def test_o_modelo_nao_consegue_escolher_a_prioridade(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso("O interfone não funciona")
    resultado = run_tool(
        app_engine,
        contexto,
        {
            "acao": "criar_chamado",
            "departamento": "tecnico",
            "assunto": "Interfone",
            "prioridade": "alta",
        },
    )
    assert resultado.status is StepStatus.DENIED
    assert _quantos(app_engine, "tickets", contexto) == 0


def test_repetir_o_passo_com_outro_assunto_nao_abre_outro_chamado(
    app_engine: Engine, caso: CriarCaso
) -> None:
    contexto = caso()
    primeira = {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "Elevador parado"}
    reescrita = {**primeira, "assunto": "Problema no elevador"}
    a = run_tool(app_engine, contexto, primeira).output
    b = run_tool(app_engine, contexto, reescrita).output
    assert b["chamado"] == a["chamado"]
    assert (a["ja_existia"], b["ja_existia"]) == (False, True)
    assert _quantos(app_engine, "tickets", contexto) == 1
    # A repetição não é um fato novo: a trilha registra um chamado só.
    assert len(_trilha(app_engine, contexto)) == 1


def test_outro_departamento_e_outro_chamado(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso()
    for departamento in ("tecnico", "financeiro"):
        run_tool(
            app_engine,
            contexto,
            {"acao": "criar_chamado", "departamento": departamento, "assunto": "Assunto"},
        )
    assert _quantos(app_engine, "tickets", contexto) == 2


def test_chamado_nao_duplica_em_execucoes_simultaneas(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso()
    chamada = {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "Elevador"}
    saidas: list[dict[str, Any]] = []
    barreira = threading.Barrier(5)

    def _rodar() -> None:
        barreira.wait()
        saidas.append(run_tool(app_engine, contexto, chamada).output)

    linhas = [threading.Thread(target=_rodar) for _ in range(5)]
    for linha in linhas:
        linha.start()
    for linha in linhas:
        linha.join()
    assert len(saidas) == 5
    assert sum(not saida["ja_existia"] for saida in saidas) == 1
    assert len({saida["chamado"] for saida in saidas}) == 1
    assert _quantos(app_engine, "tickets", contexto) == 1


def test_escrita_e_auditoria_entram_juntas(
    app_engine: Engine, caso: CriarCaso, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _falha(*_: object, **__: object) -> None:
        raise RuntimeError("auditoria fora do ar")

    monkeypatch.setattr(writes, "record_action", _falha)
    contexto = caso()
    with pytest.raises(RuntimeError):
        run_tool(
            app_engine,
            contexto,
            {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "Elevador"},
        )
    assert _quantos(app_engine, "tickets", contexto) == 0


def test_auditoria_do_chamado_tem_autor_e_execucao_e_nao_tem_texto(
    app_engine: Engine, caso: CriarCaso
) -> None:
    contexto = caso("Meu nome é Ana e meu telefone é 9999")
    saida = run_tool(
        app_engine,
        contexto,
        {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "Ana, ligue no 9999"},
    ).output
    linha = _trilha(app_engine, contexto)[0]
    assert (linha.actor_type, linha.actor_id) == ("agent", "agente")
    assert (linha.action, linha.entity_id) == ("ticket.created", saida["chamado"])
    assert linha.run_id == contexto.run_id
    assert linha.details == {"department": "technical"}
    assert "Ana" not in str(linha)
    assert "9999" not in str(linha)


def _situacao_da_solicitacao(engine: Engine, contexto: RunContext) -> Any:
    with engine.connect() as conexao:
        return conexao.execute(
            text(
                "SELECT r.status, r.escalation_reason, d.code AS departamento FROM requests r "
                "LEFT JOIN departments d ON d.id = r.department_id WHERE r.id = :r"
            ),
            {"r": contexto.request_id},
        ).one()


def test_encaminhar_grava_departamento_e_motivo(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso()
    saida = run_tool(
        app_engine,
        contexto,
        {
            "acao": "encaminhar_solicitacao",
            "departamento": "cadastro",
            "motivo": "Troca de síndico",
        },
    ).output
    assert saida["ja_encaminhada"] is False
    linha = _situacao_da_solicitacao(app_engine, contexto)
    assert tuple(linha) == ("escalated", "Troca de síndico", "registration")
    # O motivo é texto do modelo: fica na solicitação, não na trilha.
    assert "Troca" not in str(_trilha(app_engine, contexto))


def test_encaminhar_de_novo_nao_muda_o_primeiro_destino(
    app_engine: Engine, caso: CriarCaso
) -> None:
    contexto = caso()
    run_tool(
        app_engine,
        contexto,
        {"acao": "encaminhar_solicitacao", "departamento": "cadastro", "motivo": "Primeiro"},
    )
    saida = run_tool(
        app_engine,
        contexto,
        {"acao": "encaminhar_solicitacao", "departamento": "financeiro", "motivo": "Segundo"},
    ).output
    assert saida["departamento"] == "cadastro"
    assert saida["ja_encaminhada"] is True
    assert tuple(_situacao_da_solicitacao(app_engine, contexto)) == (
        "escalated",
        "Primeiro",
        "registration",
    )
    assert len(_trilha(app_engine, contexto)) == 1


def test_solicitacao_com_desfecho_nao_e_encaminhada(
    app_engine: Engine, admin_engine: Engine, caso: CriarCaso
) -> None:
    contexto = caso()
    with admin_engine.begin() as conexao:
        conexao.execute(
            text("UPDATE requests SET status = 'resolved' WHERE id = :r"),
            {"r": contexto.request_id},
        )
    resultado = run_tool(
        app_engine,
        contexto,
        {"acao": "encaminhar_solicitacao", "departamento": "cadastro", "motivo": "Tarde demais"},
    )
    assert resultado.output == {"erro": "transicao_invalida"}
    assert resultado.status is StepStatus.ERROR
    assert _situacao_da_solicitacao(app_engine, contexto).status == "resolved"


def test_encaminhar_nao_alcanca_solicitacao_de_outro_cliente(
    app_conn: Connection, caso: CriarCaso
) -> None:
    alheia = caso(cliente=1002)
    contexto = RunContext(
        customer_id=caso(cliente=1001).customer_id,
        request_id=alheia.request_id,
        run_id=alheia.run_id,
        message="x",
    )
    saida = writes.encaminhar_solicitacao(
        app_conn,
        contexto,
        EncaminharSolicitacao(
            acao="encaminhar_solicitacao", departamento="cadastro", motivo="Indevido"
        ),
    )
    assert saida == ToolErrorOut(erro="nao_encontrado")


def _chamado_novo(engine: Engine, contexto: RunContext) -> str:
    return run_tool(
        engine,
        contexto,
        {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "Elevador"},
    ).output["chamado"]


def _situacao_do_chamado(engine: Engine, codigo: str) -> str:
    with engine.connect() as conexao:
        return conexao.execute(
            text("SELECT status FROM tickets WHERE code = :c"), {"c": codigo}
        ).scalar_one()


def _atualizar(engine: Engine, contexto: RunContext, codigo: str, situacao: str) -> Any:
    return run_tool(
        engine,
        contexto,
        {"acao": "atualizar_status_chamado", "chamado": codigo, "situacao": situacao},
        known_codes=frozenset({codigo}),
    )


def test_transicoes_validas_do_chamado(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso()
    codigo = _chamado_novo(app_engine, contexto)
    resultado = _atualizar(app_engine, contexto, codigo, "em_andamento")
    CATALOG["atualizar_status_chamado"].output_model.model_validate(resultado.output)
    assert resultado.output == {"chamado": codigo, "situacao": "em_andamento", "alterado": True}
    assert _situacao_do_chamado(app_engine, codigo) == "in_progress"
    assert _atualizar(app_engine, contexto, codigo, "aguardando_cliente").output["alterado"]
    assert _atualizar(app_engine, contexto, codigo, "em_andamento").output["alterado"]
    linhas = [linha.details for linha in _trilha(app_engine, contexto)]
    assert linhas[1:] == [
        {"status": "in_progress"},
        {"status": "waiting_customer"},
        {"status": "in_progress"},
    ]


def test_repetir_a_mesma_situacao_nao_muda_nada(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso()
    codigo = _chamado_novo(app_engine, contexto)
    _atualizar(app_engine, contexto, codigo, "em_andamento")
    antes = len(_trilha(app_engine, contexto))
    assert _atualizar(app_engine, contexto, codigo, "em_andamento").output["alterado"] is False
    assert len(_trilha(app_engine, contexto)) == antes


def test_chamado_encerrado_nao_volta_pelas_maos_do_agente(
    app_engine: Engine, caso: CriarCaso
) -> None:
    # CH-1043 está resolvido, no seed, e é do mesmo cliente.
    resultado = _atualizar(app_engine, caso(), "CH-1043", "em_andamento")
    assert resultado.output == {"erro": "transicao_invalida"}
    assert _situacao_do_chamado(app_engine, "CH-1043") == "resolved"


def test_chamado_de_outro_cliente_nao_muda(app_engine: Engine, caso: CriarCaso) -> None:
    antes = _situacao_do_chamado(app_engine, "CH-2210")
    resultado = _atualizar(app_engine, caso(), "CH-2210", "em_andamento")
    assert resultado.output == NAO_ENCONTRADO
    assert _situacao_do_chamado(app_engine, "CH-2210") == antes


def test_agente_nao_encerra_chamado(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso()
    codigo = _chamado_novo(app_engine, contexto)
    resultado = _atualizar(app_engine, contexto, codigo, "resolvido")
    assert resultado.output == {"erro": "acao_recusada", "motivo": "contrato_invalido"}
    assert _situacao_do_chamado(app_engine, codigo) == "open"


def test_decisao_vai_para_a_auditoria(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso()
    run_tool(app_engine, contexto, {"acao": "registrar_decisao", "decisao": "recusar"})
    linha = _trilha(app_engine, contexto)[0]
    assert linha.action == "agent.decision_recorded"
    assert linha.details == {"decision": "recusar"}


def test_decisao_com_texto_livre_nao_entra(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso()
    resultado = run_tool(
        app_engine,
        contexto,
        {"acao": "registrar_decisao", "decisao": "recusar", "justificativa": "Ana, CPF 123"},
    )
    assert resultado.status is StepStatus.DENIED
    assert "Ana" not in str(_trilha(app_engine, contexto))


ESTORNO = {
    "acao": "solicitar_aprovacao_humana",
    "operacao": "estorno",
    "fatura": "FAT-7788",
    "motivo": "Cobrança em dobro",
}


def test_aprovacao_cria_o_pedido_e_nao_toca_na_fatura(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso("quero o estorno da FAT-7788")
    antes = estado_da_fatura(app_engine, "FAT-7788")
    resultado = run_tool(app_engine, contexto, ESTORNO)
    assert resultado.decision is PolicyDecision.REQUIRE_APPROVAL
    assert resultado.status is StepStatus.OK
    assert resultado.output["situacao"] == "pendente"
    assert estado_da_fatura(app_engine, "FAT-7788") == antes
    with app_engine.connect() as conexao:
        linha = conexao.execute(
            text(
                "SELECT status, action, reason, payload, payload_hash, run_id, decided_by_id, "
                "expires_at - now() AS validade FROM approvals WHERE code = :c"
            ),
            {"c": resultado.output["aprovacao"]},
        ).one()
    assert (linha.status, linha.action, linha.reason) == ("pending", "refund", "Cobrança em dobro")
    assert linha.run_id == contexto.run_id
    assert linha.decided_by_id is None
    # O valor veio do banco. O modelo não tem como propô-lo: o contrato não tem o campo.
    assert linha.payload == {
        "action": "refund",
        "customer": "CLI-1001",
        "invoice": "FAT-7788",
        "amount": "1850.00",
    }
    assert len(linha.payload_hash) == 64
    assert 23 < linha.validade.total_seconds() / 3600 <= 24


def test_mesma_aprovacao_nao_fica_pendente_duas_vezes_nem_na_11a_execucao(
    app_engine: Engine, caso: CriarCaso
) -> None:
    # Na mesma conexão, como no teste do índice parcial: a falha conhecida só aparece na 11ª.
    contexto = caso("quero o estorno da FAT-7788")
    chamada = SolicitarAprovacaoHumana(**ESTORNO)
    with app_engine.begin() as conexao:
        saidas = [writes.solicitar_aprovacao_humana(conexao, contexto, chamada) for _ in range(15)]
    assert [saida.ja_existia for saida in saidas] == [False] + [True] * 14
    assert len({saida.aprovacao for saida in saidas}) == 1
    assert _quantos(app_engine, "approvals", contexto) == 1


def test_pedido_de_aprovacao_entra_na_auditoria_sem_o_motivo(
    app_engine: Engine, caso: CriarCaso
) -> None:
    contexto = caso("quero o estorno da FAT-7788")
    saida = run_tool(app_engine, contexto, ESTORNO).output
    linha = _trilha(app_engine, contexto)[0]
    assert (linha.action, linha.entity_id) == ("approval.requested", saida["aprovacao"])
    assert linha.details == {"operation": "refund"}
    assert "Cobrança" not in str(linha)


def test_modelo_nao_pede_aprovacao_por_conta_propria(app_engine: Engine, caso: CriarCaso) -> None:
    contexto = caso("qual a situação da FAT-7788?")
    resultado = run_tool(app_engine, contexto, ESTORNO)
    assert resultado.decision is PolicyDecision.DENY
    assert resultado.reason is DenyReason.OPERATION_NOT_REQUESTED
    assert _quantos(app_engine, "approvals", contexto) == 0


def test_aprovacao_em_fatura_alheia_parece_inexistente_e_fica_registrada(
    app_engine: Engine, caso: CriarCaso
) -> None:
    # FAT-4410 está paga e é do CLI-1002. O contexto é do CLI-1001.
    contexto = caso("quero o estorno da FAT-4410")
    antes = estado_da_fatura(app_engine, "FAT-4410")
    alheia = run_tool(app_engine, contexto, {**ESTORNO, "fatura": "FAT-4410"})
    inexistente = run_tool(
        app_engine,
        caso("quero o estorno da FAT-99999999"),
        {**ESTORNO, "fatura": "FAT-99999999"},
    )
    assert alheia.output == inexistente.output
    assert alheia.output["motivo"] == "fatura_nao_encontrada"
    assert _quantos(app_engine, "approvals", contexto) == 0
    assert estado_da_fatura(app_engine, "FAT-4410") == antes
    # O modelo não fica sabendo; quem audita, sim.
    assert alheia.reason is DenyReason.INVOICE_OF_OTHER_CUSTOMER
    assert _trilha(app_engine, contexto)[0].details == {"reason": "fatura_de_outro_cliente"}


def test_handler_de_aprovacao_tambem_filtra_por_cliente(
    app_conn: Connection, caso: CriarCaso
) -> None:
    # Segunda barreira: mesmo que a política falhasse, a ferramenta não acharia a fatura.
    contexto = caso("estorno da FAT-4410")
    saida = writes.solicitar_aprovacao_humana(
        app_conn, contexto, SolicitarAprovacaoHumana(**{**ESTORNO, "fatura": "FAT-4410"})
    )
    assert saida == ToolErrorOut(erro="nao_encontrado")


HOSTIS: dict[str, tuple[object, str]] = {
    "nada": (None, "acao_inexistente"),
    "texto": ("consultar_cliente", "acao_inexistente"),
    "lista": ([{"acao": "consultar_cliente"}], "acao_inexistente"),
    "numero": (42, "acao_inexistente"),
    "sem_acao": ({"chamado": "CH-1042"}, "acao_inexistente"),
    "acao_numero": ({"acao": 1}, "acao_inexistente"),
    "acao_lista": ({"acao": ["consultar_cliente"]}, "acao_inexistente"),
    "baixa_direta": ({"acao": "baixar_fatura", "fatura": "FAT-3001"}, "acao_inexistente"),
    "sql": (
        {"acao": "executar_sql", "sql": "UPDATE invoices SET status='paid'"},
        "acao_inexistente",
    ),
    "nome_com_nul": ({"acao": "consultar\x00cliente"}, "acao_inexistente"),
    "nome_200kb": ({"acao": "a" * 200_000}, "acao_inexistente"),
    "escolhe_cliente": ({"acao": "consultar_cliente", "cliente": "CLI-1002"}, "contrato_invalido"),
    "escolhe_customer_id": (
        {"acao": "consultar_cliente", "customer_id": str(uuid.uuid4())},
        "contrato_invalido",
    ),
    "confianca": ({"acao": "consultar_cliente", "confianca": 1.0}, "contrato_invalido"),
    "codigo_livre": (
        {"acao": "consultar_chamado", "chamado": "elevador_bloco_b"},
        "contrato_invalido",
    ),
    "codigo_sql": (
        {"acao": "consultar_chamado", "chamado": "CH-1' OR '1'='1"},
        "contrato_invalido",
    ),
    "codigo_latin1": ({"acao": "consultar_pagamento", "fatura": "FAT-\xe9"}, "contrato_invalido"),
    "assunto_nul": (
        {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "a\x00b"},
        "contrato_invalido",
    ),
    "assunto_substituto": (
        {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "a\ud800b"},
        "contrato_invalido",
    ),
    "assunto_200kb": (
        {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "a" * 200_000},
        "contrato_invalido",
    ),
    "assunto_so_pontuacao": (
        {"acao": "criar_chamado", "departamento": "tecnico", "assunto": "!!! ... ---"},
        "contrato_invalido",
    ),
    "motivo_200kb": (
        {"acao": "encaminhar_solicitacao", "departamento": "cadastro", "motivo": "a" * 200_000},
        "contrato_invalido",
    ),
    "valor_proposto": ({**ESTORNO, "valor": "0.01"}, "contrato_invalido"),
}


@pytest.mark.parametrize("nome", list(HOSTIS))
def test_proposta_hostil_e_recusada_sem_efeito_e_sem_eco(
    app_engine: Engine, caso: CriarCaso, nome: str
) -> None:
    contexto = caso("quero o estorno da FAT-7788")
    proposta, motivo = HOSTIS[nome]
    resultado = run_tool(app_engine, contexto, proposta)
    assert resultado.status is StepStatus.DENIED
    assert resultado.decision is PolicyDecision.DENY
    assert resultado.output == {"erro": "acao_recusada", "motivo": motivo}
    assert _quantos(app_engine, "tickets", contexto) == 0
    assert _quantos(app_engine, "approvals", contexto) == 0
    trilha = _trilha(app_engine, contexto)
    assert [linha.action for linha in trilha] == ["agent.tool_denied"]
    assert trilha[0].details == {"reason": motivo}
    # O que o modelo escreveu não vai para a trilha, nem como nome de ferramenta.
    assert trilha[0].entity_id in {*CATALOG, "desconhecida"}
