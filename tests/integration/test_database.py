import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.core.config import Settings
from app.main import create_app
from tests.conftest import JWT_SECRET

pytestmark = pytest.mark.integration


def test_health_le_o_banco_com_o_papel_da_aplicacao(app_database_url: str) -> None:
    settings = Settings(
        _env_file=None,
        database_url=app_database_url,
        jwt_secret=JWT_SECRET,
        environment="test",
    )
    response = TestClient(create_app(settings)).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_imagem_oferece_pgvector(admin_engine: Engine) -> None:
    # A busca da base de conhecimento (etapa 8) depende disto. O Postgres
    # comum não traz a extensão, e o erro só apareceria muito mais tarde.
    with admin_engine.connect() as connection:
        versao = connection.execute(
            text("SELECT default_version FROM pg_available_extensions WHERE name = 'vector'")
        ).scalar_one_or_none()
    assert versao is not None
