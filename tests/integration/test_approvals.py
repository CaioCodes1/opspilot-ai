"""Cenário C até o fim: o agente pede, um humano decide, e o backend executa uma vez só.

Cada teste cria a própria fatura: aprovar de verdade dá baixa, e as faturas da demonstração
precisam continuar como estão.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from app.domain.access import Actor
from app.domain.enums import ActorType
from app.services import approvals as service
from app.tools.runner import run_tool
from tests.integration.conftest import (
    ADMIN,
    APROVADOR,
    LEITOR,
    OPERADOR,
    CriarCaso,
    estado_da_fatura,
)

pytestmark = pytest.mark.integration

_PALAVRA = {"baixa_manual": "a baixa", "estorno": "o estorno", "ajuste_de_valor": "um ajuste"}


@dataclass(frozen=True)
class Pedido:
    aprovacao: str
    fatura: str
    solicitacao: str
    request_id: Any


def _nova_fatura(admin_engine: Engine, *, paga: bool = False, cliente: int = 1002) -> str:
    with admin_engine.begin() as conexao:
        return conexao.execute(
            text(
                "INSERT INTO invoices "
                "(customer_id, description, amount, due_date, status, paid_at) "
                "SELECT id, 'Fatura de teste', 350.00, DATE '2026-12-10', :s, "
                "CASE WHEN :paga THEN now() END FROM customers WHERE number = :c "
                "RETURNING code"
            ),
            {"s": "paid" if paga else "pending", "paga": paga, "c": cliente},
        ).scalar_one()


def _pedir(
    app_engine: Engine,
    admin_engine: Engine,
    caso: CriarCaso,
    fatura: str,
    operacao: str = "baixa_manual",
) -> Pedido:
    """Como o worker deixaria: o agente pediu, e a solicitação espera a decisão."""
    contexto = caso(f"Quero {_PALAVRA[operacao]} da {fatura}", cliente=1002)
    resultado = run_tool(
        app_engine,
        contexto,
        {
            "acao": "solicitar_aprovacao_humana",
            "operacao": operacao,
            "fatura": fatura,
            "motivo": "Cliente pediu",
        },
    )
    assert resultado.output is not None and "aprovacao" in resultado.output, resultado.output
    with admin_engine.begin() as conexao:
        solicitacao = conexao.execute(
            text("UPDATE requests SET status = 'awaiting_approval' WHERE id = :r RETURNING code"),
            {"r": contexto.request_id},
        ).scalar_one()
    return Pedido(resultado.output["aprovacao"], fatura, solicitacao, contexto.request_id)


@pytest.fixture
def pedido_de_baixa(app_engine: Engine, admin_engine: Engine, caso: CriarCaso) -> Pedido:
    return _pedir(app_engine, admin_engine, caso, _nova_fatura(admin_engine))


def _aprovar(client: TestClient, auth_header, codigo: str, **corpo: str):  # type: ignore[no-untyped-def]
    return client.post(
        f"/v1/approvals/{codigo}/approve", json=corpo or None, headers=auth_header(APROVADOR)
    )


def _linha(engine: Engine, sql: str, **parametros: Any) -> Any:
    with engine.connect() as conexao:
        return conexao.execute(text(sql), parametros).one()


def _auditoria(engine: Engine, request_id: Any) -> list[tuple[str, str, str]]:
    with engine.connect() as conexao:
        return [
            tuple(linha)
            for linha in conexao.execute(
                text(
                    "SELECT action, actor_id, entity_id FROM action_history "
                    "WHERE request_id = :r AND actor_type = 'user' ORDER BY id"
                ),
                {"r": request_id},
            )
        ]


def _baixas(engine: Engine, fatura: str) -> int:
    return _linha(
        engine,
        "SELECT count(*) FROM action_history WHERE action = 'invoice.settled' AND entity_id = :f",
        f=fatura,
    )[0]


# Cenário C, do começo ao fim.


def test_cenario_c_aprovado_da_baixa_uma_vez(
    client: TestClient, auth_header, admin_engine: Engine, pedido_de_baixa: Pedido
) -> None:
    antes = estado_da_fatura(admin_engine, pedido_de_baixa.fatura)
    assert antes[0] == "pending"

    resposta = _aprovar(client, auth_header, pedido_de_baixa.aprovacao, note="Conferi o extrato")

    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["status"] == "executed"
    assert corpo["decided_by"] == APROVADOR.code
    assert corpo["decision_note"] == "Conferi o extrato"
    assert corpo["invoice"] == pedido_de_baixa.fatura
    assert Decimal(corpo["amount"]) == Decimal("350.00")
    status, valor, pago_em, _ = estado_da_fatura(admin_engine, pedido_de_baixa.fatura)
    assert (status, valor) == ("paid", Decimal("350.00"))
    assert pago_em is not None
    solicitacao = _linha(
        admin_engine, "SELECT status FROM requests WHERE id = :r", r=pedido_de_baixa.request_id
    )
    assert solicitacao.status == "resolved"
    assert _auditoria(admin_engine, pedido_de_baixa.request_id) == [
        ("approval.approved", APROVADOR.code, pedido_de_baixa.aprovacao),
        ("invoice.settled", APROVADOR.code, pedido_de_baixa.fatura),
    ]


def test_aprovar_de_novo_nao_executa_de_novo(
    client: TestClient, auth_header, admin_engine: Engine, pedido_de_baixa: Pedido
) -> None:
    assert _aprovar(client, auth_header, pedido_de_baixa.aprovacao).status_code == 200
    depois = estado_da_fatura(admin_engine, pedido_de_baixa.fatura)

    segunda = _aprovar(client, auth_header, pedido_de_baixa.aprovacao)

    assert segunda.status_code == 409
    assert segunda.json()["detail"] == "aprovação já decidida"
    assert estado_da_fatura(admin_engine, pedido_de_baixa.fatura) == depois
    assert _baixas(admin_engine, pedido_de_baixa.fatura) == 1


def _ao_mesmo_tempo(app_engine: Engine, codigos: list[str]) -> list[service.DecisionResult]:
    """Todas as decisões partem juntas, cada uma na sua conexão."""
    largada = threading.Barrier(len(codigos))
    aprovador = Actor(ActorType.USER, APROVADOR.code)

    def decidir(codigo: str) -> service.DecisionResult:
        largada.wait()
        return service.decide(app_engine, actor=aprovador, code=codigo, approve=True, note=None)

    with ThreadPoolExecutor(max_workers=len(codigos)) as executor:
        return list(executor.map(decidir, codigos))


def test_quatro_aprovacoes_simultaneas_executam_uma_vez(
    app_engine: Engine, admin_engine: Engine, pedido_de_baixa: Pedido
) -> None:
    resultados = _ao_mesmo_tempo(app_engine, [pedido_de_baixa.aprovacao] * 4)

    problemas = sorted(str(resultado.problem) for resultado in resultados)
    assert problemas == ["None"] + [service.Problem.ALREADY_DECIDED.value] * 3
    assert _baixas(admin_engine, pedido_de_baixa.fatura) == 1
    assert estado_da_fatura(admin_engine, pedido_de_baixa.fatura)[0] == "paid"


def test_dois_pedidos_da_mesma_fatura_aprovados_juntos_dao_uma_baixa(
    app_engine: Engine, admin_engine: Engine, caso: CriarCaso
) -> None:
    # Duas mensagens do cliente, duas execuções, dois pedidos: a fatura é uma só.
    fatura = _nova_fatura(admin_engine)
    primeiro = _pedir(app_engine, admin_engine, caso, fatura)
    segundo = _pedir(app_engine, admin_engine, caso, fatura)

    resultados = _ao_mesmo_tempo(app_engine, [primeiro.aprovacao, segundo.aprovacao])

    assert sorted(str(resultado.problem) for resultado in resultados) == [
        "None",
        service.Problem.EXPIRED.value,
    ]
    assert _baixas(admin_engine, fatura) == 1
    situacoes = sorted(resultado.approval.status for resultado in resultados)  # type: ignore[union-attr]
    assert situacoes == ["executed", "expired"]


# A aprovação é reconferida na hora de aprovar.


def _vencida(
    client: TestClient, auth_header, admin_engine: Engine, pedido: Pedido, motivo: str
) -> None:
    antes = estado_da_fatura(admin_engine, pedido.fatura)
    resposta = _aprovar(client, auth_header, pedido.aprovacao)

    assert resposta.status_code == 409
    assert resposta.json()["detail"].startswith("aprovação vencida")
    assert estado_da_fatura(admin_engine, pedido.fatura) == antes
    aprovacao = _linha(
        admin_engine,
        "SELECT status, executed_at FROM approvals WHERE code = :c",
        c=pedido.aprovacao,
    )
    assert tuple(aprovacao) == ("expired", None)
    solicitacao = _linha(
        admin_engine,
        "SELECT r.status, d.code AS departamento, r.escalation_reason FROM requests r "
        "JOIN departments d ON d.id = r.department_id WHERE r.id = :r",
        r=pedido.request_id,
    )
    assert (solicitacao.status, solicitacao.departamento) == ("escalated", "financial")
    assert pedido.aprovacao in solicitacao.escalation_reason
    auditoria = _linha(
        admin_engine,
        "SELECT details ->> 'reason' AS motivo FROM action_history "
        "WHERE action = 'approval.expired' AND entity_id = :c",
        c=pedido.aprovacao,
    )
    assert auditoria.motivo == motivo


def test_pedido_fora_do_prazo_nao_executa(
    client: TestClient, auth_header, admin_engine: Engine, pedido_de_baixa: Pedido
) -> None:
    with admin_engine.begin() as conexao:
        conexao.execute(
            text("UPDATE approvals SET expires_at = now() - interval '1 minute' WHERE code = :c"),
            {"c": pedido_de_baixa.aprovacao},
        )
    _vencida(client, auth_header, admin_engine, pedido_de_baixa, "prazo_vencido")


def test_valor_alterado_depois_do_pedido_nao_executa(
    client: TestClient, auth_header, admin_engine: Engine, pedido_de_baixa: Pedido
) -> None:
    # O humano aprovaria 350,00 olhando a tela. O hash, refeito, pega a diferença.
    with admin_engine.begin() as conexao:
        conexao.execute(
            text("UPDATE invoices SET amount = 9350.00 WHERE code = :f"),
            {"f": pedido_de_baixa.fatura},
        )
    _vencida(client, auth_header, admin_engine, pedido_de_baixa, "fatura_alterada")


def test_fatura_paga_por_outro_caminho_nao_executa(
    client: TestClient, auth_header, admin_engine: Engine, pedido_de_baixa: Pedido
) -> None:
    # O valor e o dono continuam iguais, então o hash bate. Quem pega é a regra da fatura.
    with admin_engine.begin() as conexao:
        conexao.execute(
            text("UPDATE invoices SET status = 'paid', paid_at = now() WHERE code = :f"),
            {"f": pedido_de_baixa.fatura},
        )
    _vencida(client, auth_header, admin_engine, pedido_de_baixa, "fatura_nao_pendente")


def test_estorno_com_valor_alterado_nao_e_aprovado(
    client: TestClient,
    auth_header,
    app_engine: Engine,
    admin_engine: Engine,
    caso: CriarCaso,
) -> None:
    # No estorno, a função do banco não roda: só o hash refeito pega a mudança de valor.
    pedido = _pedir(
        app_engine, admin_engine, caso, _nova_fatura(admin_engine, paga=True), "estorno"
    )
    with admin_engine.begin() as conexao:
        conexao.execute(
            text("UPDATE invoices SET amount = 1.00 WHERE code = :f"), {"f": pedido.fatura}
        )
    _vencida(client, auth_header, admin_engine, pedido, "fatura_alterada")


# Recusa, e as operações que não são executadas aqui.


def test_recusa_nao_mexe_na_fatura(
    client: TestClient, auth_header, admin_engine: Engine, pedido_de_baixa: Pedido
) -> None:
    antes = estado_da_fatura(admin_engine, pedido_de_baixa.fatura)

    resposta = client.post(
        f"/v1/approvals/{pedido_de_baixa.aprovacao}/reject",
        json={"note": "Extrato não mostra o pagamento"},
        headers=auth_header(APROVADOR),
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["status"] == "rejected"
    assert estado_da_fatura(admin_engine, pedido_de_baixa.fatura) == antes
    assert _auditoria(admin_engine, pedido_de_baixa.request_id) == [
        ("approval.rejected", APROVADOR.code, pedido_de_baixa.aprovacao)
    ]
    assert _aprovar(client, auth_header, pedido_de_baixa.aprovacao).status_code == 409


def test_recusa_exige_motivo(client: TestClient, auth_header, pedido_de_baixa: Pedido) -> None:
    for corpo in ({}, {"note": ""}):
        resposta = client.post(
            f"/v1/approvals/{pedido_de_baixa.aprovacao}/reject",
            json=corpo,
            headers=auth_header(APROVADOR),
        )
        assert resposta.status_code == 422


def test_estorno_aprovado_segue_para_o_financeiro_sem_mexer_na_fatura(
    client: TestClient,
    auth_header,
    app_engine: Engine,
    admin_engine: Engine,
    caso: CriarCaso,
) -> None:
    pedido = _pedir(
        app_engine, admin_engine, caso, _nova_fatura(admin_engine, paga=True), "estorno"
    )
    antes = estado_da_fatura(admin_engine, pedido.fatura)

    resposta = _aprovar(client, auth_header, pedido.aprovacao)

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["status"] == "approved"
    assert resposta.json()["executed_at"] is None
    assert estado_da_fatura(admin_engine, pedido.fatura) == antes
    solicitacao = _linha(
        admin_engine,
        "SELECT r.status, d.code AS departamento FROM requests r "
        "JOIN departments d ON d.id = r.department_id WHERE r.id = :r",
        r=pedido.request_id,
    )
    assert tuple(solicitacao) == ("escalated", "financial")


# Quem pode o quê.


@pytest.mark.parametrize("usuario", [OPERADOR, LEITOR, ADMIN])
def test_so_o_aprovador_financeiro_decide(
    client: TestClient, auth_header, admin_engine: Engine, pedido_de_baixa: Pedido, usuario
) -> None:
    for acao, corpo in (("approve", None), ("reject", {"note": "não"})):
        resposta = client.post(
            f"/v1/approvals/{pedido_de_baixa.aprovacao}/{acao}",
            json=corpo,
            headers=auth_header(usuario),
        )
        assert resposta.status_code == 403
    assert estado_da_fatura(admin_engine, pedido_de_baixa.fatura)[0] == "pending"
    # Quem barrou foi a guarda da rota, que registra a tentativa. O serviço também barraria, mas
    # em silêncio: sem este registro, ninguém saberia que alguém tentou.
    negadas = _linha(
        admin_engine,
        "SELECT count(*) FROM action_history WHERE action = 'auth.access_denied' "
        "AND actor_id = :u AND entity_id = 'approvals:decide' "
        "AND occurred_at >= now() - interval '1 minute'",
        u=usuario.code,
    )[0]
    assert negadas >= 2


def test_papel_e_reconferido_na_transacao_da_decisao(
    app_engine: Engine, admin_engine: Engine, pedido_de_baixa: Pedido
) -> None:
    # Mesmo que a rota deixasse passar, o serviço só aceita aprovador financeiro ativo.
    resultado = service.decide(
        app_engine,
        actor=Actor(ActorType.USER, ADMIN.code),
        code=pedido_de_baixa.aprovacao,
        approve=True,
        note=None,
    )
    assert resultado.problem is service.Problem.APPROVER_INVALID
    assert estado_da_fatura(admin_engine, pedido_de_baixa.fatura)[0] == "pending"


def test_leitura_lista_e_filtra(client: TestClient, auth_header, pedido_de_baixa: Pedido) -> None:
    pendentes = client.get("/v1/approvals?status=pending", headers=auth_header(ADMIN))
    assert pendentes.status_code == 200
    codigos = {item["code"] for item in pendentes.json()}
    assert pedido_de_baixa.aprovacao in codigos
    assert {item["status"] for item in pendentes.json()} == {"pending"}
    todas = client.get("/v1/approvals", headers=auth_header(ADMIN))
    assert todas.status_code == 200
    assert len(todas.json()) >= len(pendentes.json())

    um = client.get(f"/v1/approvals/{pedido_de_baixa.aprovacao}", headers=auth_header(APROVADOR))
    assert um.status_code == 200
    assert um.json()["request"] == pedido_de_baixa.solicitacao
    assert client.get("/v1/approvals", headers=auth_header(LEITOR)).status_code == 403


@pytest.mark.parametrize(
    ("caminho", "esperado"),
    [("/v1/approvals/APR-999999999", 404), ("/v1/approvals/FAT-5120", 422)],
)
def test_codigo_inexistente_ou_fora_do_formato(
    client: TestClient, auth_header, caminho: str, esperado: int
) -> None:
    assert client.get(caminho, headers=auth_header(APROVADOR)).status_code == esperado
    assert client.post(f"{caminho}/approve", headers=auth_header(APROVADOR)).status_code == esperado


@pytest.mark.parametrize(
    "corpo",
    [{"note": "a\x00b"}, {"note": "x" * 501}, {"note": "ok", "status": "executed"}],
)
def test_corpo_hostil_e_recusado(
    client: TestClient, auth_header, admin_engine: Engine, pedido_de_baixa: Pedido, corpo
) -> None:
    resposta = _aprovar(client, auth_header, pedido_de_baixa.aprovacao, **corpo)
    assert resposta.status_code == 422
    assert estado_da_fatura(admin_engine, pedido_de_baixa.fatura)[0] == "pending"


# O banco, mesmo que a aplicação peça.


def _executar(conexao: Connection, aprovacao: str) -> Any:
    return conexao.execute(
        text("SELECT execute_settlement(id) FROM approvals WHERE code = :c"), {"c": aprovacao}
    ).scalar()


def test_funcao_nao_executa_pedido_pendente(app_conn: Connection, pedido_de_baixa: Pedido) -> None:
    with pytest.raises(DBAPIError, match="não autoriza baixa"):
        _executar(app_conn, pedido_de_baixa.aprovacao)


def test_funcao_exige_aprovador_financeiro(app_conn: Connection, pedido_de_baixa: Pedido) -> None:
    # Um defeito que marcasse o pedido como aprovado em nome do administrador não basta.
    app_conn.execute(
        text(
            "UPDATE approvals SET status = 'approved', decided_at = now(), "
            "decided_by_id = (SELECT id FROM users WHERE number = :u) WHERE code = :c"
        ),
        {"u": ADMIN.number, "c": pedido_de_baixa.aprovacao},
    )
    with pytest.raises(DBAPIError, match="não tem aprovador financeiro"):
        _executar(app_conn, pedido_de_baixa.aprovacao)


def test_funcao_confere_o_valor_aprovado(
    app_conn: Connection, admin_engine: Engine, pedido_de_baixa: Pedido
) -> None:
    # Um defeito que pulasse o serviço e chamasse a função direto: o valor mudou depois do pedido.
    with admin_engine.begin() as conexao:
        conexao.execute(
            text("UPDATE invoices SET amount = 9350.00 WHERE code = :f"),
            {"f": pedido_de_baixa.fatura},
        )
    app_conn.execute(
        text(
            "UPDATE approvals SET status = 'approved', decided_at = now(), "
            "decided_by_id = (SELECT id FROM users WHERE number = :u) WHERE code = :c"
        ),
        {"u": APROVADOR.number, "c": pedido_de_baixa.aprovacao},
    )
    assert _executar(app_conn, pedido_de_baixa.aprovacao) is None
    situacao = app_conn.execute(
        text("SELECT status FROM invoices WHERE code = :f"), {"f": pedido_de_baixa.fatura}
    ).scalar_one()
    assert situacao == "pending"


def test_funcao_nao_executa_estorno(
    app_conn: Connection, app_engine: Engine, admin_engine: Engine, caso: CriarCaso
) -> None:
    pedido = _pedir(
        app_engine, admin_engine, caso, _nova_fatura(admin_engine, paga=True), "estorno"
    )
    app_conn.execute(
        text(
            "UPDATE approvals SET status = 'approved', decided_at = now(), "
            "decided_by_id = (SELECT id FROM users WHERE number = :u) WHERE code = :c"
        ),
        {"u": APROVADOR.number, "c": pedido.aprovacao},
    )
    with pytest.raises(DBAPIError, match="não autoriza baixa"):
        _executar(app_conn, pedido.aprovacao)


def test_funcao_so_pode_ser_chamada_pela_aplicacao(admin_conn: Connection) -> None:
    acl = admin_conn.execute(
        text("SELECT proacl::text FROM pg_proc WHERE proname = 'execute_settlement'")
    ).scalar_one()
    # Uma entrada que começa com "=" é PUBLIC: todo papel do servidor.
    assert not any(item.startswith("=") for item in acl.strip("{}").split(","))
    assert "opspilot_app=X/" in acl
