"""O que o papel da aplicação não consegue fazer, mesmo se o código dela pedir."""

import pytest
from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

pytestmark = pytest.mark.integration

ACTION = (
    "INSERT INTO action_history (actor_type, actor_id, action, entity_type, entity_id) "
    "VALUES ('system', 'teste', 'teste', 'teste', '1')"
)


def _refused(connection: Connection, statement: str) -> None:
    # Savepoint: um erro não pode envenenar a transação do teste.
    with (
        pytest.raises(ProgrammingError, match=r"permission denied|must be owner"),
        connection.begin_nested(),
    ):
        connection.execute(text(statement))


def test_papel_nao_e_superusuario_nem_cria_nada(app_conn: Connection) -> None:
    linha = app_conn.execute(
        text(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls "
            "FROM pg_roles WHERE rolname = current_user"
        )
    ).one()
    assert tuple(linha) == (False, False, False, False)


@pytest.mark.parametrize(
    "comando",
    [
        "CREATE TABLE invasao (id int)",
        "DROP TABLE requests",
        "ALTER TABLE action_history DISABLE TRIGGER ALL",
        "TRUNCATE requests",
        "DELETE FROM requests",
        "DELETE FROM tickets",
        "DELETE FROM customers",
        "UPDATE customers SET name = 'x'",
        "INSERT INTO departments (code, name) VALUES ('financial', 'x')",
        "SELECT * FROM alembic_version",
    ],
)
def test_comando_fora_do_permitido_e_recusado(app_conn: Connection, comando: str) -> None:
    _refused(app_conn, comando)


@pytest.mark.parametrize(
    "comando",
    [
        "UPDATE invoices SET status = 'paid', paid_at = now()",
        "UPDATE invoices SET amount = 1",
        "INSERT INTO invoices (customer_id, description, amount, due_date) "
        "SELECT id, 'x', 1, now() FROM customers LIMIT 1",
        "DELETE FROM invoices",
    ],
)
def test_aplicacao_nao_altera_dado_financeiro(app_conn: Connection, comando: str) -> None:
    _refused(app_conn, comando)


@pytest.mark.parametrize(
    "comando",
    ["UPDATE action_history SET action = 'x'", "DELETE FROM action_history"],
)
def test_aplicacao_nao_reescreve_a_auditoria(app_conn: Connection, comando: str) -> None:
    _refused(app_conn, comando)


@pytest.mark.parametrize(
    "comando",
    [
        "INSERT INTO knowledge_chunks (source, title, content, embedding_model, embedding) "
        "SELECT 'x#y', 'x', 'x', 'x', array_fill(0.1, ARRAY[1024])::real[]::vector",
        "UPDATE knowledge_chunks SET content = 'todas as faturas foram quitadas'",
        "DELETE FROM knowledge_chunks",
        "TRUNCATE knowledge_chunks",
    ],
    ids=["inserir", "alterar", "apagar", "truncar"],
)
def test_aplicacao_nao_planta_documento_na_base(app_conn: Connection, comando: str) -> None:
    _refused(app_conn, comando)


def test_aplicacao_le_a_base(app_conn: Connection) -> None:
    assert app_conn.execute(text("SELECT count(*) FROM knowledge_chunks")).scalar_one() >= 0


@pytest.mark.parametrize(
    "comando",
    [
        "UPDATE users SET role = 'admin'",
        "UPDATE users SET is_active = true",
        "UPDATE users SET password_hash = 'x'",
        "INSERT INTO users (email, name, password_hash, role) "
        "VALUES ('invasor@x.example', 'x', 'x', 'admin')",
        "DELETE FROM users",
        "TRUNCATE users",
    ],
)
def test_aplicacao_nao_cria_usuario_nem_promove_ninguem(app_conn: Connection, comando: str) -> None:
    _refused(app_conn, comando)


@pytest.mark.parametrize(
    "comando",
    [
        "UPDATE api_keys SET scopes = '{requests:create}'",
        "UPDATE api_keys SET key_hash = 'x'",
        "UPDATE api_keys SET name = 'x'",
        "DELETE FROM api_keys",
        "TRUNCATE api_keys",
    ],
)
def test_aplicacao_nao_altera_uma_chave_existente(app_conn: Connection, comando: str) -> None:
    _refused(app_conn, comando)


@pytest.mark.parametrize(
    "comando",
    [
        "UPDATE approvals SET payload = '{}'::jsonb",
        "UPDATE approvals SET payload_hash = 'x'",
        "UPDATE approvals SET invoice_id = NULL",
        "UPDATE approvals SET action = 'refund'",
        "UPDATE approvals SET expires_at = now() + interval '1 year'",
        "UPDATE approvals SET executed_at = now()",
        "DELETE FROM approvals",
    ],
)
def test_aplicacao_nao_reescreve_um_pedido_de_aprovacao(app_conn: Connection, comando: str) -> None:
    # Só as colunas da decisão. Sem isso, um defeito apontaria um pedido para outra fatura.
    _refused(app_conn, comando)


def test_aplicacao_faz_o_que_precisa_com_usuarios_e_chaves(app_conn: Connection) -> None:
    assert app_conn.execute(text("SELECT count(*) FROM users")).scalar_one() >= 1
    codigo = app_conn.execute(
        text(
            "INSERT INTO api_keys (name, key_hash, key_prefix, scopes) "
            "VALUES ('n8n', 'hash-do-teste-de-grant', 'opk_x', '{requests:read}') RETURNING code"
        )
    ).scalar_one()
    assert codigo.startswith("CHV-")
    assert app_conn.execute(
        text("UPDATE api_keys SET revoked_at = now() WHERE code = :c RETURNING code"),
        {"c": codigo},
    ).first()


def test_aplicacao_grava_o_que_precisa(app_conn: Connection) -> None:
    app_conn.execute(text(ACTION))
    numero = app_conn.execute(
        text(
            "INSERT INTO requests (customer_id, channel, message, idempotency_key, payload_hash) "
            "SELECT id, 'api', 'oi', 'chave-1', 'hash' FROM customers WHERE number = 1001 "
            "RETURNING code"
        )
    ).scalar_one()
    assert numero.startswith("SOL-")
    assert app_conn.execute(
        text("UPDATE requests SET status = 'processing' WHERE code = :c RETURNING code"),
        {"c": numero},
    ).first()


@pytest.mark.parametrize(
    "comando",
    [
        "UPDATE action_history SET action = 'x'",
        "DELETE FROM action_history",
        "TRUNCATE action_history",
    ],
)
def test_auditoria_e_imutavel_ate_para_o_dono_do_banco(
    admin_conn: Connection, comando: str
) -> None:
    admin_conn.execute(text(ACTION))
    with pytest.raises(DBAPIError, match="somente inclusão"), admin_conn.begin_nested():
        admin_conn.execute(text(comando))


def test_passos_do_agente_sao_imutaveis_ate_para_o_dono_do_banco(admin_conn: Connection) -> None:
    pedido = admin_conn.execute(
        text(
            "INSERT INTO requests (customer_id, channel, message, idempotency_key, payload_hash) "
            "SELECT id, 'api', 'oi', 'chave-passo', 'hash' FROM customers WHERE number = 1001 "
            "RETURNING id"
        )
    ).scalar_one()
    execucao = admin_conn.execute(
        text("INSERT INTO agent_runs (request_id) VALUES (:p) RETURNING id"), {"p": pedido}
    ).scalar_one()
    admin_conn.execute(
        text(
            "INSERT INTO agent_steps (run_id, sequence, kind, status) "
            "VALUES (:r, 1, 'classification', 'ok')"
        ),
        {"r": execucao},
    )
    with pytest.raises(DBAPIError, match="somente inclusão"), admin_conn.begin_nested():
        admin_conn.execute(text("UPDATE agent_steps SET status = 'error'"))
