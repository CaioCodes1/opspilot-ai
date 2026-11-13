"""O modelo fora do ar de verdade: o adaptador real do Ollama, contra servidores de verdade que
falham do jeito que um Ollama caído falha. Nada aqui usa o modelo falso.

O que se prova: a solicitação termina em `failed`, com o motivo certo, sem nada escrito em nome do
cliente, e em tempo limitado. Nunca `resolved`.
"""

import socket
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, text

from app.agent.loop import AgentLimits
from app.agent.worker import process_next_run
from app.llm.ollama import OllamaProvider

pytestmark = pytest.mark.integration


def _porta_livre() -> int:
    with socket.socket() as conexao:
        conexao.bind(("127.0.0.1", 0))
        porta: int = conexao.getsockname()[1]
        return porta


@pytest.fixture(autouse=True)
def fila_so_deste_teste(admin_engine: Engine) -> None:
    with admin_engine.begin() as conexao:
        conexao.execute(
            text(
                "UPDATE agent_runs SET status = 'failed', locked_until = NULL "
                "WHERE status = 'queued' OR (status = 'running' AND locked_until IS NOT NULL)"
            )
        )


def _enfileirar(admin_engine: Engine) -> uuid.UUID:
    with admin_engine.begin() as conexao:
        pedido = conexao.execute(
            text(
                "INSERT INTO requests "
                "(customer_id, channel, message, idempotency_key, payload_hash) "
                "SELECT id, 'api', 'O portão não fecha.', :k, 'h' FROM customers "
                "WHERE number = 1001 RETURNING id"
            ),
            {"k": uuid.uuid4().hex},
        ).scalar_one()
        conexao.execute(text("INSERT INTO agent_runs (request_id) VALUES (:r)"), {"r": pedido})
    return pedido


def _estado(admin_engine: Engine, pedido: uuid.UUID) -> dict[str, Any]:
    with admin_engine.connect() as conexao:
        linha = conexao.execute(
            text(
                "SELECT r.status AS solicitacao, ar.status AS execucao, ar.outcome, ar.error_code, "
                "(SELECT count(*) FROM tickets WHERE request_id = r.id) AS chamados, "
                "(SELECT count(*) FROM approvals WHERE request_id = r.id) AS aprovacoes "
                "FROM requests r JOIN agent_runs ar ON ar.request_id = r.id WHERE r.id = :r"
            ),
            {"r": pedido},
        ).one()
    return dict(linha._mapping)


@pytest.fixture
def servidor_mudo() -> Iterator[str]:
    """Aceita a conexão e nunca responde: o Ollama travado, carregando ou sem memória."""
    escuta = socket.socket()
    escuta.bind(("127.0.0.1", 0))
    escuta.listen()
    abertas: list[socket.socket] = []
    parar = threading.Event()

    def aceitar() -> None:
        escuta.settimeout(0.2)
        while not parar.is_set():
            try:
                conexao, _ = escuta.accept()
            except TimeoutError:
                continue
            abertas.append(conexao)

    linha = threading.Thread(target=aceitar, daemon=True)
    linha.start()
    yield f"http://127.0.0.1:{escuta.getsockname()[1]}"
    parar.set()
    linha.join(timeout=2)
    for conexao in abertas:
        conexao.close()
    escuta.close()


def _ler_pedido_inteiro(conexao: socket.socket) -> None:
    # Responder antes de o cliente terminar de enviar fecharia a conexão no meio: isso seria
    # outra falha (conexão), não a que este servidor imita (resposta inválida).
    dados = b""
    while b"\r\n\r\n" not in dados:
        dados += conexao.recv(65536)
    cabecalho, corpo = dados.split(b"\r\n\r\n", 1)
    tamanho = next(
        int(linha.split(b":", 1)[1])
        for linha in cabecalho.split(b"\r\n")
        if linha.lower().startswith(b"content-length:")
    )
    while len(corpo) < tamanho:
        corpo += conexao.recv(65536)


@pytest.fixture
def servidor_que_responde_lixo() -> Iterator[str]:
    """Responde HTTP 200 com um corpo que não é JSON: um proxy no meio, ou o Ollama quebrado."""
    escuta = socket.socket()
    escuta.bind(("127.0.0.1", 0))
    escuta.listen()
    parar = threading.Event()
    corpo = b"<html>erro interno</html>"

    def responder() -> None:
        escuta.settimeout(0.2)
        while not parar.is_set():
            try:
                conexao, _ = escuta.accept()
            except TimeoutError:
                continue
            with conexao:
                _ler_pedido_inteiro(conexao)
                conexao.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: "
                    + str(len(corpo)).encode()
                    + b"\r\nConnection: close\r\n\r\n"
                    + corpo
                )

    linha = threading.Thread(target=responder, daemon=True)
    linha.start()
    yield f"http://127.0.0.1:{escuta.getsockname()[1]}"
    parar.set()
    linha.join(timeout=2)
    escuta.close()


def _rodar(app_engine: Engine, url: str) -> tuple[Any, float]:
    with OllamaProvider(
        base_url=url, model="qwen2.5:7b", connect_timeout_s=0.5, request_timeout_s=1.0
    ) as provedor:
        inicio = time.monotonic()
        resultado = process_next_run(app_engine, provedor, limits=AgentLimits(max_llm_attempts=2))
        return resultado, time.monotonic() - inicio


@pytest.mark.parametrize(
    ("servidor", "codigo"),
    [
        ("porta_fechada", "llm_unavailable"),
        ("servidor_mudo", "llm_timeout"),
        ("servidor_que_responde_lixo", "llm_invalid_response"),
    ],
)
def test_modelo_fora_termina_em_falha_e_nunca_em_resolvido(
    request: pytest.FixtureRequest,
    app_engine: Engine,
    admin_engine: Engine,
    servidor: str,
    codigo: str,
) -> None:
    url = (
        f"http://127.0.0.1:{_porta_livre()}"
        if servidor == "porta_fechada"
        else request.getfixturevalue(servidor)
    )
    pedido = _enfileirar(admin_engine)

    resultado, segundos = _rodar(app_engine, url)

    assert resultado is not None
    assert _estado(admin_engine, pedido) == {
        "solicitacao": "failed",
        "execucao": "failed",
        "outcome": None,
        "error_code": codigo,
        "chamados": 0,
        "aprovacoes": 0,
    }
    # Duas tentativas de no máximo 1 s cada, com folga: o worker não fica preso.
    assert segundos < 10
