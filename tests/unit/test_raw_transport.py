"""Bytes crus nos cabeçalhos. O `TestClient` recodifica o que recebe e não reproduz isto,
então os testes montam o `scope` à mão e falam com um uvicorn de verdade por socket."""

import asyncio
import json
import socket
import threading
import time
from collections.abc import Iterator

import pytest
import uvicorn
from fastapi import FastAPI

from app.core.config import Settings
from app.main import create_app
from tests.conftest import JWT_SECRET

SETTINGS = Settings(
    _env_file=None,
    database_url="postgresql+psycopg://u:s@127.0.0.1:1/d",
    jwt_secret=JWT_SECRET,
    environment="test",
)
AUTH = b"authorization"
KEY = b"x-api-key"


def _chamar(app: FastAPI, path: str, cabecalhos: list[tuple[bytes, bytes]]) -> tuple[int, bytes]:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": cabecalhos,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    enviado: list[dict] = []

    async def receber() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def enviar(mensagem: dict) -> None:
        enviado.append(mensagem)

    asyncio.run(app(scope, receber, enviar))
    status = next(m["status"] for m in enviado if m["type"] == "http.response.start")
    corpo = b"".join(m.get("body", b"") for m in enviado if m["type"] == "http.response.body")
    return status, corpo


@pytest.mark.parametrize(
    ("nome", "valor"),
    [
        (AUTH, b"Bearer caf\xe9"),
        (AUTH, b"Bearer \xff\xfe\xfd"),
        (AUTH, b"Bearer abc\x00def"),
        (AUTH, b"Bearer " + b"a" * 200_000),
        (AUTH, b"Bearer " + b"\xe9" * 200_000),
        (AUTH, b"\xe9\xe9\xe9 token"),
        (AUTH, b"Bearer a.b.c\xe9"),
        (AUTH, b"Bearer ...!!!"),
        (KEY, b"opk_caf\xe9"),
        (KEY, b"opk_" + b"\xe9" * 43),
        (KEY, b"opk_" + b"a" * 42 + b"\xff"),
        (KEY, b"\x00"),
        (KEY, b"opk_" + b"a" * 42 + b"\x00"),
        (KEY, b"a" * 200_000),
        (KEY, b"\xff" * 200_000),
        (KEY, b"!!!"),
    ],
    ids=[
        "bearer_latin1",
        "bearer_binario",
        "bearer_nul",
        "bearer_200kb",
        "bearer_200kb_latin1",
        "esquema_latin1",
        "bearer_jwt_latin1",
        "bearer_pontuacao",
        "chave_latin1",
        "chave_latin1_tamanho_certo",
        "chave_byte_invalido_no_fim",
        "chave_nul",
        "chave_nul_tamanho_certo",
        "chave_200kb",
        "chave_200kb_binaria",
        "chave_pontuacao",
    ],
)
def test_bytes_hostis_no_cabecalho_viram_401_nao_500(nome: bytes, valor: bytes) -> None:
    # O banco está fora do ar: se algum destes chegasse a consultar, a resposta seria 503.
    status, corpo = _chamar(create_app(SETTINGS), "/v1/auth/me", [(nome, valor)])
    assert status == 401
    assert json.loads(corpo) == {"detail": "não autenticado"}


@pytest.mark.parametrize(
    ("nome", "valor"),
    [(AUTH, b"Bearer caf\xe9"), (KEY, b"\xff\xfe"), (b"user-agent", b"caf\xe9")],
    ids=["bearer_latin1", "chave_binaria", "user_agent_latin1"],
)
def test_rota_publica_nao_quebra_com_cabecalho_hostil(nome: bytes, valor: bytes) -> None:
    status, _ = _chamar(create_app(SETTINGS), "/health/live", [(nome, valor)])
    assert status == 200


@pytest.fixture
def servidor_real() -> Iterator[int]:
    # Porta escolhida pelo sistema: o teste não disputa a 8002 com a pilha.
    soquete = socket.socket()
    soquete.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    soquete.bind(("127.0.0.1", 0))
    porta = soquete.getsockname()[1]
    config = uvicorn.Config(
        create_app(SETTINGS), log_level="critical", lifespan="off", access_log=False
    )
    servidor = uvicorn.Server(config)
    linha = threading.Thread(target=servidor.run, kwargs={"sockets": [soquete]}, daemon=True)
    linha.start()
    limite = time.monotonic() + 10
    while not servidor.started:
        if time.monotonic() > limite:
            raise RuntimeError("o uvicorn não subiu a tempo")
        time.sleep(0.01)
    yield porta
    servidor.should_exit = True
    linha.join(timeout=10)
    soquete.close()


def _status_por_socket(porta: int, cabecalho: bytes) -> int:
    pedido = (
        b"GET /v1/auth/me HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
        + cabecalho
        + b"\r\n\r\n"
    )
    with socket.create_connection(("127.0.0.1", porta), timeout=10) as conexao:
        conexao.settimeout(10)
        try:
            conexao.sendall(pedido)
            resposta = b""
            while chunk := conexao.recv(4096):
                resposta += chunk
        except ConnectionError:
            # O servidor pode fechar enquanto o cliente ainda envia um cabeçalho enorme.
            if not resposta:
                return 0
    return int(resposta.split(b" ", 2)[1])


@pytest.mark.parametrize(
    "cabecalho",
    [
        b"Authorization: Bearer caf\xe9",
        b"Authorization: Bearer \xff\xfe\xfd",
        b"X-API-Key: opk_caf\xe9",
        b"X-API-Key: opk_" + b"\xe9" * 43,
    ],
    ids=["bearer_latin1", "bearer_binario", "chave_latin1", "chave_latin1_tamanho_certo"],
)
def test_uvicorn_de_verdade_com_latin1_responde_401(servidor_real: int, cabecalho: bytes) -> None:
    assert _status_por_socket(servidor_real, cabecalho) == 401


@pytest.mark.parametrize(
    "cabecalho",
    [
        b"Authorization: Bearer abc\x00def",
        b"X-API-Key: \x00",
        b"Authorization: Bearer " + b"a" * 200_000,
        b"X-API-Key: " + b"a" * 200_000,
    ],
    ids=["bearer_nul", "chave_nul", "bearer_200kb", "chave_200kb"],
)
def test_uvicorn_de_verdade_recusa_nul_e_tamanho_excessivo(
    servidor_real: int, cabecalho: bytes
) -> None:
    # Quem recusa pode ser o próprio uvicorn (400), a guarda (401) ou a conexão fechada (0).
    # O que não pode é 200, nem 500.
    assert _status_por_socket(servidor_real, cabecalho) in {0, 400, 401, 431}
