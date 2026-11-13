"""O banco derrubado de verdade, com a API e o worker ligados.

    .venv/Scripts/python -m pytest -m falhas

Fica fora do `verificar.sh` porque para o contêiner do banco de testes: os outros testes perderiam
o banco no meio. No fim, o banco é recriado do zero.

Dois jeitos de cair, que o sistema sente diferente:
- **parado** (`docker stop`): a conexão é recusada. Tudo responde 503 em segundos.
- **travado** (`docker pause`): a conexão fica aberta e ninguém responde. Medido em 13/11/2026: a
  consulta fica presa sem fim, porque o driver só tem prazo para conectar, não para ler. O teste
  disso está marcado como falha esperada, de propósito: no dia em que for consertado, ele avisa.
"""

import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.agent.worker import run_forever
from app.core.config import Settings, WorkerSettings
from app.db.migrate import alembic_config
from app.db.session import build_engine
from app.llm.fake import FakeLLM
from app.main import create_app
from tests.conftest import JWT_SECRET
from tests.integration.conftest import LEITOR, prepare_database

pytestmark = [pytest.mark.integration, pytest.mark.falhas]

CONTAINER = "opspilot-db-test-1"
# connect_timeout (3 s) + pool_timeout (3 s), com folga.
LIMITE_PARA_503_S = 10


def _docker(*argumentos: str) -> None:
    subprocess.run(  # noqa: S603 - comando fixo
        ["docker", *argumentos],  # noqa: S607 - o docker do PATH é o que o projeto usa
        check=True,
        capture_output=True,
        timeout=120,
    )


def _esperar_banco(admin_engine: Engine) -> None:
    limite = time.monotonic() + 60
    while time.monotonic() < limite:
        try:
            with admin_engine.connect() as conexao:
                conexao.execute(text("SELECT 1"))
            return
        except Exception:  # ainda subindo
            time.sleep(1)
    pytest.fail("o banco de testes não voltou em 60 s")


@pytest.fixture
def banco_de_volta_no_fim(
    test_database_url: str, admin_engine: Engine, app_engine: Engine
) -> Iterator[None]:
    yield
    # Despausa ou religa, o que for preciso. O banco fica em memória: parado, perdeu tudo.
    for acao in ("unpause", "start"):
        subprocess.run(  # noqa: S603 - comando fixo
            ["docker", acao, CONTAINER],  # noqa: S607 - o docker do PATH
            capture_output=True,
            check=False,
        )
    admin_engine.dispose()
    _esperar_banco(admin_engine)
    command.downgrade(alembic_config(test_database_url), "base")
    prepare_database(test_database_url)
    app_engine.dispose()


@pytest.fixture
def api(app_database_url: str) -> Iterator[TestClient]:
    configuracao = Settings(
        _env_file=None,
        database_url=app_database_url,
        jwt_secret=JWT_SECRET,
        environment="test",
    )
    with TestClient(create_app(configuracao)) as cliente:
        yield cliente


def _cronometrar(chamada: Callable[[], Any]) -> tuple[Any, float]:
    inicio = time.monotonic()
    resultado = chamada()
    return resultado, time.monotonic() - inicio


def test_banco_parado_vira_503_rapido_e_volta_sozinho(
    banco_de_volta_no_fim: None,
    api: TestClient,
    auth_header,
    criar_chave,
    admin_engine: Engine,
    test_database_url: str,
) -> None:
    chave = {"X-API-Key": criar_chave("requests:create", "requests:read")["key"]}
    leitor = auth_header(LEITOR)
    assert api.get("/health").status_code == 200  # pool quente

    _docker("stop", CONTAINER)

    chamadas = {
        "health": lambda: api.get("/health"),
        "entrada": lambda: api.post(
            "/v1/requests",
            json={"customer": "CLI-1001", "message": "oi"},
            headers={**chave, "Idempotency-Key": "banco-fora"},
        ),
        "painel": lambda: api.get("/v1/dashboard", headers=leitor),
        "login": lambda: api.post(
            "/v1/auth/login", json={"email": LEITOR.email, "password": "qualquer"}
        ),
    }
    for nome, chamada in chamadas.items():
        resposta, segundos = _cronometrar(chamada)
        # 503, nunca 500 nem 401: a falha é do banco, não da credencial de quem chamou.
        assert resposta.status_code == 503, (nome, resposta.text)
        assert segundos < LIMITE_PARA_503_S, (nome, segundos)
        assert "opspilot" not in resposta.text.lower()  # nada de host, usuário ou senha

    # O processo da API continua de pé: quem orquestra não deve matá-lo em laço.
    assert api.get("/health/live").status_code == 200


def test_worker_sobrevive_ao_banco_parado(
    banco_de_volta_no_fim: None, app_database_url: str
) -> None:
    engine = build_engine(
        WorkerSettings(
            _env_file=None, database_url=app_database_url, ollama_url="http://127.0.0.1:9"
        )
    )
    voltas = 0

    def parar() -> bool:
        nonlocal voltas
        voltas += 1
        return voltas > 3

    _docker("stop", CONTAINER)
    try:
        # Sem exceção: cada volta registra "banco indisponível" e tenta de novo.
        run_forever(engine, FakeLLM(), should_stop=parar, sleep=lambda _: None)
    finally:
        engine.dispose()
    assert voltas == 4


@pytest.mark.xfail(
    strict=True,
    reason="banco travado prende a conexão do pool: o driver não tem prazo de leitura "
    "(medido em 13/11/2026; ver docs/relatorio.md)",
)
def test_banco_travado_tambem_vira_503(banco_de_volta_no_fim: None, api: TestClient) -> None:
    assert api.get("/health").status_code == 200  # pool quente
    _docker("pause", CONTAINER)
    resultado: dict[str, Any] = {}

    def chamar() -> None:
        resultado["status"] = api.get("/health").status_code

    linha = threading.Thread(target=chamar, daemon=True)
    linha.start()
    linha.join(timeout=LIMITE_PARA_503_S * 3)
    _docker("unpause", CONTAINER)
    linha.join(timeout=30)
    assert resultado.get("status") == 503
