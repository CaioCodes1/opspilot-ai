"""Regras que o próprio banco garante, para qualquer código que escreva nele."""

import uuid

import pytest
from sqlalchemy import Connection, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from app.db.models import AgentRun

pytestmark = pytest.mark.integration


def _request(connection: Connection, key: str = "chave", number: int = 1001) -> uuid.UUID:
    return connection.execute(
        text(
            "INSERT INTO requests (customer_id, channel, message, idempotency_key, payload_hash) "
            "SELECT id, 'api', 'oi', :k, 'hash' FROM customers WHERE number = :n RETURNING id"
        ),
        {"k": key, "n": number},
    ).scalar_one()


def _violates(connection: Connection, constraint: str, statement: str, **params: object) -> None:
    with pytest.raises(IntegrityError, match=constraint), connection.begin_nested():
        connection.execute(text(statement), params)


def test_mesma_chave_de_idempotencia_nao_cria_duas_solicitacoes(app_conn: Connection) -> None:
    _request(app_conn, "repetida")
    with (
        pytest.raises(IntegrityError, match="uq_requests_customer_id_idempotency_key"),
        app_conn.begin_nested(),
    ):
        _request(app_conn, "repetida")


def test_chave_de_idempotencia_e_por_cliente(app_conn: Connection) -> None:
    _request(app_conn, "mesma", 1001)
    _request(app_conn, "mesma", 1002)


@pytest.mark.parametrize("tamanho", [0, 4001])
def test_mensagem_fora_do_limite_e_recusada(app_conn: Connection, tamanho: int) -> None:
    _violates(
        app_conn,
        "ck_requests_message_length",
        "INSERT INTO requests (customer_id, channel, message, idempotency_key, payload_hash) "
        "SELECT id, 'api', :m, 'k', 'h' FROM customers WHERE number = 1001",
        m="x" * tamanho,
    )


def test_valor_fora_do_enum_e_recusado(app_conn: Connection) -> None:
    pedido = _request(app_conn)
    _violates(
        app_conn,
        "ck_requests_status",
        "UPDATE requests SET status = 'invadido' WHERE id = :p",
        p=pedido,
    )


def test_so_uma_execucao_ativa_por_solicitacao(app_conn: Connection) -> None:
    pedido = _request(app_conn)
    insercao = "INSERT INTO agent_runs (request_id) VALUES (:p)"
    app_conn.execute(text(insercao), {"p": pedido})
    _violates(app_conn, "uq_agent_runs_active_request", insercao, p=pedido)


def test_execucao_terminada_libera_uma_nova(app_conn: Connection) -> None:
    pedido = _request(app_conn)
    app_conn.execute(
        text("INSERT INTO agent_runs (request_id, status) VALUES (:p, 'failed')"), {"p": pedido}
    )
    app_conn.execute(text("INSERT INTO agent_runs (request_id) VALUES (:p)"), {"p": pedido})


def test_on_conflict_no_indice_parcial_sobrevive_ao_plano_generico(app_conn: Connection) -> None:
    # A falha conhecida só aparece na 11ª execução por conexão: o psycopg prepara o
    # comando depois de 5 e o PostgreSQL passa ao plano genérico depois de mais 5.
    pedido = _request(app_conn)
    comando = (
        insert(AgentRun)
        .values(request_id=pedido)
        .on_conflict_do_nothing(
            index_elements=["request_id"],
            index_where=text("status IN ('queued', 'running')"),
        )
        .returning(AgentRun.id)
    )
    criadas = [app_conn.execute(comando).first() for _ in range(15)]
    assert [linha is not None for linha in criadas] == [True] + [False] * 14


def test_execucao_concluida_precisa_de_desfecho(app_conn: Connection) -> None:
    pedido = _request(app_conn)
    _violates(
        app_conn,
        "ck_agent_runs_outcome_matches",
        "INSERT INTO agent_runs (request_id, status) VALUES (:p, 'completed')",
        p=pedido,
    )


def test_mesma_ordem_de_passo_nao_entra_duas_vezes(app_conn: Connection) -> None:
    pedido = _request(app_conn)
    execucao = app_conn.execute(
        text("INSERT INTO agent_runs (request_id) VALUES (:p) RETURNING id"), {"p": pedido}
    ).scalar_one()
    passo = (
        "INSERT INTO agent_steps (run_id, sequence, kind, status) VALUES (:r, 1, 'tool_call', 'ok')"
    )
    app_conn.execute(text(passo), {"r": execucao})
    _violates(app_conn, "uq_agent_steps_run_id_sequence", passo, r=execucao)


def test_mesmo_chamado_nao_e_aberto_duas_vezes(app_conn: Connection) -> None:
    chamado = (
        "INSERT INTO tickets (customer_id, department_id, subject, description, dedupe_key) "
        "SELECT c.id, d.id, 'a', 'b', 'chave-do-chamado' FROM customers c, departments d "
        "WHERE c.number = 1001 AND d.code = 'technical'"
    )
    app_conn.execute(text(chamado))
    _violates(app_conn, "uq_tickets_dedupe_key", chamado)


def test_chamado_terminado_precisa_de_data(app_conn: Connection) -> None:
    _violates(
        app_conn,
        "ck_tickets_finished_has_date",
        "UPDATE tickets SET status = 'resolved', resolved_at = NULL WHERE number = 1042",
    )


def test_codigo_vem_do_numero_e_nao_pode_ser_escolhido(app_conn: Connection) -> None:
    pedido = _request(app_conn)
    codigo = app_conn.execute(
        text("SELECT code, number FROM requests WHERE id = :p"), {"p": pedido}
    ).one()
    assert codigo.code == f"SOL-{codigo.number}"
    assert codigo.number >= 10000


def _approval_values(connection: Connection) -> dict[str, object]:
    pedido = _request(connection)
    execucao = connection.execute(
        text("INSERT INTO agent_runs (request_id) VALUES (:p) RETURNING id"), {"p": pedido}
    ).scalar_one()
    return {"p": pedido, "r": execucao}


APPROVAL = (
    "INSERT INTO approvals (request_id, run_id, action, payload, payload_hash, reason, expires_at) "
    "VALUES (:p, :r, 'refund', '{}', 'hash-da-acao', 'motivo', now() + interval '1 day')"
)


# Os UPDATE abaixo filtram pelo pedido criado no teste: o banco já tem pedidos decididos e
# executados por outros testes, e um UPDATE sem filtro esbarraria neles.


def test_mesma_acao_nao_fica_pendente_duas_vezes(app_conn: Connection) -> None:
    valores = _approval_values(app_conn)
    app_conn.execute(text(APPROVAL), valores)
    _violates(app_conn, "uq_approvals_pending_action", APPROVAL, **valores)


def test_aprovacao_decidida_precisa_de_data(app_conn: Connection) -> None:
    valores = _approval_values(app_conn)
    app_conn.execute(text(APPROVAL), valores)
    _violates(
        app_conn,
        "ck_approvals_decided_has_date",
        "UPDATE approvals SET status = 'approved' WHERE request_id = :p",
        **valores,
    )


def test_aprovacao_executada_precisa_de_data_de_execucao(app_conn: Connection) -> None:
    valores = _approval_values(app_conn)
    app_conn.execute(text(APPROVAL), valores)
    _violates(
        app_conn,
        "ck_approvals_executed_date",
        "UPDATE approvals SET status = 'executed', decided_at = now() WHERE request_id = :p",
        **valores,
    )


@pytest.mark.parametrize("estado", ["approved", "rejected"])
def test_decisao_humana_precisa_de_autor(app_conn: Connection, estado: str) -> None:
    valores = _approval_values(app_conn)
    app_conn.execute(text(APPROVAL), valores)
    _violates(
        app_conn,
        "ck_approvals_human_decision_has_author",
        "UPDATE approvals SET status = :s, decided_at = now() WHERE request_id = :p",
        s=estado,
        **valores,
    )


def test_expirar_nao_precisa_de_autor(app_conn: Connection) -> None:
    # Quem expira um pedido é o relógio, não uma pessoa.
    valores = _approval_values(app_conn)
    app_conn.execute(text(APPROVAL), valores)
    assert app_conn.execute(
        text(
            "UPDATE approvals SET status = 'expired', decided_at = now() WHERE request_id = :p "
            "RETURNING id"
        ),
        valores,
    ).first()


def test_decisao_com_autor_real_e_aceita_e_autor_falso_nao(app_conn: Connection) -> None:
    valores = _approval_values(app_conn)
    app_conn.execute(text(APPROVAL), valores)
    decisao = (
        "UPDATE approvals SET status = 'approved', decided_at = now(), decided_by_id = :u "
        "WHERE request_id = :p RETURNING id"
    )
    _violates(
        app_conn,
        "fk_approvals_decided_by_id_users",
        decisao,
        u=uuid.UUID("00000000-0000-7000-8000-000000000000"),
        **valores,
    )
    autor = app_conn.execute(text("SELECT id FROM users WHERE number = 9002")).scalar_one()
    assert app_conn.execute(text(decisao), {"u": autor, **valores}).first()


USUARIO = "INSERT INTO users (email, name, password_hash, role) VALUES (:e, 'Teste', 'hash', :r)"


@pytest.mark.parametrize(
    ("restricao", "email", "papel"),
    [
        ("ck_users_email_lowercase", "Maiuscula@teste.example", "viewer"),
        ("ck_users_role", "papel@teste.example", "superadmin"),
        ("uq_users_email", "admin@teste.example", "viewer"),
    ],
)
def test_usuario_invalido_e_recusado_ate_para_o_dono(
    admin_conn: Connection, restricao: str, email: str, papel: str
) -> None:
    _violates(admin_conn, restricao, USUARIO, e=email, r=papel)


CHAVE = (
    "INSERT INTO api_keys (name, key_hash, key_prefix, scopes) "
    "VALUES ('teste', :h, 'opk_x', CAST(:s AS varchar[]))"
)


@pytest.mark.parametrize(
    ("restricao", "escopos"),
    [
        ("ck_api_keys_scopes_allowed", "{api_keys:manage}"),
        ("ck_api_keys_scopes_allowed", "{requests:read,approvals:decide}"),
        ("ck_api_keys_scopes_not_empty", "{}"),
    ],
)
def test_escopo_indevido_e_recusado_ate_para_o_dono(
    admin_conn: Connection, restricao: str, escopos: str
) -> None:
    _violates(admin_conn, restricao, CHAVE, h="hash-do-teste", s=escopos)


def test_mesma_chave_nao_entra_duas_vezes(admin_conn: Connection) -> None:
    valores = {"h": "hash-repetido", "s": "{requests:read}"}
    admin_conn.execute(text(CHAVE), valores)
    _violates(admin_conn, "uq_api_keys_key_hash", CHAVE, **valores)


def test_usuario_com_decisao_registrada_nao_pode_ser_apagado(admin_conn: Connection) -> None:
    valores = _approval_values(admin_conn)
    admin_conn.execute(text(APPROVAL), valores)
    admin_conn.execute(
        text(
            "UPDATE approvals SET status = 'approved', decided_at = now(), decided_by_id = "
            "(SELECT id FROM users WHERE number = 9002) WHERE request_id = :p"
        ),
        valores,
    )
    _violates(
        admin_conn, "fk_approvals_decided_by_id_users", "DELETE FROM users WHERE number = 9002"
    )


@pytest.mark.parametrize(
    ("restricao", "comando"),
    [
        ("ck_invoices_amount_positive", "UPDATE invoices SET amount = 0 WHERE number = 3001"),
        ("ck_invoices_amount_positive", "UPDATE invoices SET amount = -5 WHERE number = 3001"),
        ("ck_invoices_paid_has_date", "UPDATE invoices SET status = 'paid' WHERE number = 3001"),
        ("ck_invoices_paid_has_date", "UPDATE invoices SET paid_at = now() WHERE number = 3001"),
    ],
)
def test_fatura_inconsistente_e_recusada_ate_para_o_dono(
    admin_conn: Connection, restricao: str, comando: str
) -> None:
    _violates(admin_conn, restricao, comando)


def test_cliente_com_fatura_nao_pode_ser_apagado(admin_conn: Connection) -> None:
    _violates(admin_conn, "fk_invoices_customer_id_customers", "DELETE FROM customers")
