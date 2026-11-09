import re

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text

from app.db.base import Base
from app.db.migrate import alembic_config
from app.domain.access import SERVICE_SCOPES
from tests.integration.conftest import prepare_database

pytestmark = pytest.mark.integration


def _tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def test_migracao_desce_ate_o_zero_e_sobe_de_novo(
    admin_engine: Engine, app_engine: Engine, test_database_url: str
) -> None:
    config = alembic_config(test_database_url)
    try:
        command.downgrade(config, "base")
        assert _tables(admin_engine) <= {"alembic_version"}
        with admin_engine.connect() as connection:
            assert not connection.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = 'opspilot_app'")
            ).first()
            assert not connection.execute(
                text("SELECT 1 FROM pg_proc WHERE proname = 'reject_change_to_append_only'")
            ).first()
    finally:
        # Devolve o banco no estado que os outros testes esperam, mesmo se algo falhar.
        prepare_database(test_database_url)
        # O papel foi recriado: conexões abertas ainda pertencem ao papel antigo.
        app_engine.dispose()
    assert set(Base.metadata.tables) <= _tables(admin_engine)


def test_descer_so_a_etapa_4_preserva_a_etapa_3(
    admin_engine: Engine, app_engine: Engine, test_database_url: str
) -> None:
    config = alembic_config(test_database_url)
    try:
        command.downgrade(config, "0001")
        tabelas = _tables(admin_engine)
        assert not tabelas & {"users", "api_keys"}
        assert "approvals" in tabelas
        colunas = {coluna["name"] for coluna in inspect(admin_engine).get_columns("approvals")}
        assert "decided_by_id" not in colunas
    finally:
        prepare_database(test_database_url)
        app_engine.dispose()


def test_descer_so_a_etapa_8_tira_a_base_e_o_pgvector(
    admin_engine: Engine, app_engine: Engine, test_database_url: str
) -> None:
    config = alembic_config(test_database_url)
    try:
        command.downgrade(config, "0003")
        assert "knowledge_chunks" not in _tables(admin_engine)
        assert "requests" in _tables(admin_engine)
        with admin_engine.connect() as connection:
            assert not connection.execute(
                text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
            ).first()
    finally:
        prepare_database(test_database_url)
        app_engine.dispose()


def test_descer_so_a_etapa_9_tira_o_executor_e_devolve_o_grant(
    admin_engine: Engine, app_engine: Engine, test_database_url: str
) -> None:
    def estado() -> tuple[bool, bool]:
        with admin_engine.connect() as connection:
            funcao = connection.execute(
                text("SELECT 1 FROM pg_proc WHERE proname = 'execute_settlement'")
            ).first()
            payload = connection.execute(
                text(
                    "SELECT has_column_privilege('opspilot_app', 'approvals', 'payload', 'UPDATE')"
                )
            ).scalar_one()
        return funcao is not None, payload

    assert estado() == (True, False)
    config = alembic_config(test_database_url)
    try:
        command.downgrade(config, "0004")
        assert estado() == (False, True)
    finally:
        prepare_database(test_database_url)
        app_engine.dispose()
    assert estado() == (True, False)


def test_escopos_do_banco_sao_os_de_chave_de_servico(admin_engine: Engine) -> None:
    # Mesmo motivo do teste de enums abaixo: o `alembic check` não compara CHECK.
    with admin_engine.connect() as connection:
        definicao = connection.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_api_keys_scopes_allowed'"
            )
        ).scalar_one()
    assert set(re.findall(r"'([^']+)'", definicao)) == {scope.value for scope in SERVICE_SCOPES}


def test_modelos_e_migracoes_nao_divergem(admin_engine: Engine, test_database_url: str) -> None:
    # Sem exceção: nenhuma diferença entre o que os modelos dizem e o que o banco tem.
    command.check(alembic_config(test_database_url))


def test_check_do_banco_aceita_exatamente_os_valores_de_cada_enum(admin_engine: Engine) -> None:
    # O `alembic check` não compara CHECK. Um valor novo no enum do Python passaria
    # por ele e só quebraria em produção, na primeira gravação.
    with admin_engine.connect() as connection:
        definicoes = dict(
            connection.execute(
                text(
                    "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE contype = 'c' AND connamespace = 'public'::regnamespace"
                )
            ).all()
        )
    # A convenção de nomes não pode ter sido aplicada duas vezes.
    assert not [nome for nome in definicoes if "_ck_" in nome]
    conferidas = 0
    for tabela in Base.metadata.tables.values():
        for coluna in tabela.columns:
            valores = getattr(coluna.type, "enums", None)
            if not valores:
                continue
            definicao = definicoes[f"ck_{tabela.name}_{coluna.name}"]
            for valor in valores:
                assert f"'{valor}'" in definicao, f"{tabela.name}.{coluna.name}: {valor}"
            # Cada valor aparece entre um par de aspas: nada sobrando no banco.
            assert definicao.count("'") == 2 * len(valores), f"{tabela.name}.{coluna.name}"
            conferidas += 1
    assert conferidas >= 17
