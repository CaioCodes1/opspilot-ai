import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.core.config import Settings
from app.main import create_app

pytestmark = pytest.mark.integration


def test_health_le_o_banco_de_verdade(test_database_url: str) -> None:
    settings = Settings(_env_file=None, database_url=test_database_url, environment="test")
    response = TestClient(create_app(settings)).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_imagem_oferece_pgvector(test_database_url: str) -> None:
    # A busca da base de conhecimento (etapa 8) depende disto. O Postgres
    # comum não traz a extensão, e o erro só apareceria muito mais tarde.
    engine = create_engine(test_database_url)
    with engine.connect() as connection:
        versao = connection.execute(
            text("SELECT default_version FROM pg_available_extensions WHERE name = 'vector'")
        ).scalar_one_or_none()
    engine.dispose()
    assert versao is not None
