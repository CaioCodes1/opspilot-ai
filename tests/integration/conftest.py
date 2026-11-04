from collections.abc import Iterator
from datetime import date

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, create_engine, make_url

from app.db.base import APP_ROLE
from app.db.migrate import alembic_config, enable_app_role
from app.db.seed import seed

APP_PASSWORD = "senha-do-papel-de-teste"
SEED_DATE = date(2026, 11, 4)


def prepare_database(admin_url: str) -> None:
    """Sobe do zero. Roda de novo depois do teste que desfaz as migrações."""
    command.upgrade(alembic_config(admin_url), "head")
    enable_app_role(admin_url, APP_PASSWORD)
    engine = create_engine(admin_url)
    seed(engine, SEED_DATE)
    engine.dispose()


@pytest.fixture(scope="session")
def app_database_url(test_database_url: str) -> str:
    command.downgrade(alembic_config(test_database_url), "base")
    prepare_database(test_database_url)
    return (
        make_url(test_database_url)
        .set(username=APP_ROLE, password=APP_PASSWORD)
        .render_as_string(hide_password=False)
    )


@pytest.fixture(scope="session")
def admin_engine(test_database_url: str, app_database_url: str) -> Iterator[Engine]:
    engine = create_engine(test_database_url)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def app_engine(app_database_url: str) -> Iterator[Engine]:
    engine = create_engine(app_database_url)
    yield engine
    engine.dispose()


def _rolled_back(engine: Engine) -> Iterator[Connection]:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


@pytest.fixture
def app_conn(app_engine: Engine) -> Iterator[Connection]:
    """Conexão com as permissões reais da API. Nada do teste fica gravado."""
    yield from _rolled_back(app_engine)


@pytest.fixture
def admin_conn(admin_engine: Engine) -> Iterator[Connection]:
    """Conexão de dono do banco, para provar o que vale até para ele."""
    yield from _rolled_back(admin_engine)
