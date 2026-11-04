from datetime import date

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, text

from app.db.migrate import alembic_config
from app.db.seed import CUSTOMERS, INVOICES, TICKETS, seed
from tests.integration.conftest import prepare_database

pytestmark = pytest.mark.integration


def test_rodar_de_novo_nao_duplica_nem_altera_nada(admin_engine: Engine) -> None:
    def contagem() -> tuple[int, ...]:
        with admin_engine.connect() as connection:
            return tuple(
                connection.execute(
                    text(f"SELECT count(*) FROM {tabela}")  # noqa: S608
                ).scalar_one()
                for tabela in ("customers", "invoices", "tickets")
            )

    antes = contagem()
    criadas = seed(admin_engine, date(2030, 1, 1))
    assert criadas == {"customers": 0, "invoices": 0, "tickets": 0}
    assert contagem() == antes == (len(CUSTOMERS), len(INVOICES), len(TICKETS))


def test_seed_nao_fabrica_indicadores(
    admin_engine: Engine, app_engine: Engine, test_database_url: str
) -> None:
    # O dashboard calcula resultados destas tabelas: elas só podem ter o que aconteceu.
    # Banco refeito do zero: os testes da API gravam auditoria de verdade, em outra sessão.
    command.downgrade(alembic_config(test_database_url), "base")
    prepare_database(test_database_url)
    app_engine.dispose()
    with admin_engine.connect() as connection:
        for tabela in ("requests", "agent_runs", "agent_steps", "approvals", "action_history"):
            total = connection.execute(
                text(f"SELECT count(*) FROM {tabela}")  # noqa: S608
            ).scalar_one()
            assert total == 0, tabela


def test_os_cenarios_da_demonstracao_existem(app_conn: Connection) -> None:
    # Cenário A: chamado em andamento, do cliente 1001.
    chamado = app_conn.execute(
        text(
            "SELECT t.status, c.code AS cliente FROM tickets t "
            "JOIN customers c ON c.id = t.customer_id WHERE t.code = 'CH-1042'"
        )
    ).one()
    assert (chamado.status, chamado.cliente) == ("in_progress", "CLI-1001")
    # Cenário B: pendente, vencida, sem pagamento registrado.
    fatura = app_conn.execute(
        text("SELECT status, paid_at, due_date FROM invoices WHERE code = 'FAT-3001'")
    ).one()
    assert fatura.status == "pending"
    assert fatura.paid_at is None
    assert fatura.due_date < date(2026, 11, 4)
    # Cenário C: outra fatura pendente, de outro cliente, para o pedido de baixa.
    assert (
        app_conn.execute(text("SELECT status FROM invoices WHERE code = 'FAT-5120'")).scalar_one()
        == "pending"
    )


def test_contatos_sao_inequivocamente_ficticios(app_conn: Connection) -> None:
    for linha in app_conn.execute(
        text("SELECT name, contact_name, contact_email, contact_phone FROM customers")
    ):
        assert "Fictício" in linha.name
        assert linha.contact_name.endswith("Exemplo")
        assert linha.contact_email.endswith(".example")
        assert linha.contact_phone.startswith("+55 00 ")
