"""O painel inteiro, sem nada falso: tela do Streamlit -> cliente HTTP -> API real -> banco real.

A API sobe num servidor de verdade, numa porta livre, porque o cliente do painel fala HTTP como
falaria em produção. O que se compara é o painel com a própria API no mesmo instante, não com
um número escrito aqui.
"""

import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from app.core.config import Settings
from app.main import create_app
from dashboard import client as cliente_do_painel
from tests.integration.conftest import LEITOR, USER_PASSWORD

pytestmark = pytest.mark.integration

ARQUIVO = str(Path(__file__).resolve().parents[2] / "dashboard" / "app.py")


def _porta_livre() -> int:
    with socket.socket() as conexao:
        conexao.bind(("127.0.0.1", 0))
        porta: int = conexao.getsockname()[1]
        return porta


@pytest.fixture
def api_real(api_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    porta = _porta_livre()
    servidor = uvicorn.Server(
        uvicorn.Config(create_app(api_settings), host="127.0.0.1", port=porta, log_level="warning")
    )
    linha = threading.Thread(target=servidor.run, daemon=True)
    linha.start()
    limite = time.monotonic() + 30
    while not servidor.started:
        assert time.monotonic() < limite, "a API não subiu"
        time.sleep(0.1)
    url = f"http://127.0.0.1:{porta}"
    monkeypatch.setattr(cliente_do_painel, "API_URL", url)
    yield url
    servidor.should_exit = True
    linha.join(timeout=10)


def _entrar(senha: str) -> AppTest:
    tela = AppTest.from_file(ARQUIVO, default_timeout=60)
    tela.run()
    tela.text_input[0].input(LEITOR.email)
    tela.text_input[1].input(senha)
    tela.button[0].click()
    tela.run()
    return tela


def test_painel_mostra_o_que_a_api_calcula(api_real: str, client: TestClient, auth_header) -> None:
    tela = _entrar(USER_PASSWORD)
    assert not tela.exception
    # Período padrão do painel: últimas 24 horas.
    metricas = {metrica.label: metrica.value for metrica in tela.metric}

    tudo = client.get("/v1/dashboard", headers=auth_header(LEITOR)).json()
    tela.sidebar.selectbox[0].select("Tudo").run()
    metricas_tudo = {metrica.label: metrica.value for metrica in tela.metric}

    assert metricas_tudo["Solicitações"] == str(sum(tudo["requests_by_status"].values()))
    assert metricas_tudo["Resolvidas sem pessoa"] == str(tudo["resolved_without_human"])
    assert metricas_tudo["Falharam"] == str(tudo["requests_by_status"]["failed"])
    # Nas últimas 24 horas cabem, no máximo, todas.
    assert int(metricas["Solicitações"]) <= int(metricas_tudo["Solicitações"])


def test_senha_errada_nao_entra(api_real: str) -> None:
    tela = _entrar("senha-errada")
    assert [erro.value for erro in tela.error] == ["E-mail ou senha incorretos."]
    assert "token" not in tela.session_state
