import logging

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from tests.conftest import JWT_SECRET

# Nada escuta na porta 1: a falha de conexão é real, não um dublê.
BANCO_FORA_DO_AR = "postgresql+psycopg://usuario:senha-secreta@127.0.0.1:1/opspilot"


def client_sem_banco(environment: str = "test") -> TestClient:
    settings = Settings(
        _env_file=None,
        database_url=BANCO_FORA_DO_AR,
        jwt_secret=JWT_SECRET,
        environment=environment,
    )
    return TestClient(create_app(settings))


def test_live_responde_sem_banco() -> None:
    response = client_sem_banco().get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_devolve_503_com_banco_fora_do_ar() -> None:
    response = client_sem_banco().get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "database": "unavailable"}


def test_falha_do_banco_nao_vaza_credencial(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        response = client_sem_banco().get("/health")
    assert "senha-secreta" not in response.text
    assert "usuario" not in response.text
    assert "senha-secreta" not in caplog.text


def test_documentacao_some_em_producao() -> None:
    client = client_sem_banco(environment="production")
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_documentacao_existe_em_desenvolvimento() -> None:
    assert client_sem_banco(environment="development").get("/docs").status_code == 200
