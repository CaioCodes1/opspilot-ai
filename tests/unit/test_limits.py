"""O limite de tamanho do corpo, direto no protocolo ASGI: assim dá para mandar o que um cliente
HTTP comum não manda, como um tamanho que não é número ou um corpo em partes sem tamanho."""

import asyncio
from typing import Any

import pytest

from app.core.limits import MAX_BODY_BYTES, BodySizeLimit


class _App:
    """Lê o corpo inteiro, como o FastAPI faz, e responde 200 com o tamanho lido."""

    def __init__(self) -> None:
        self.read = 0

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        while True:
            message = await receive()
            self.read += len(message.get("body", b""))
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": str(self.read).encode()})


def _chamar(headers: list[tuple[bytes, bytes]], partes: list[bytes]) -> tuple[int, _App]:
    app = _App()
    enviadas: list[dict[str, Any]] = []
    fila = [
        {"type": "http.request", "body": parte, "more_body": i < len(partes) - 1}
        for i, parte in enumerate(partes)
    ]

    async def receive() -> dict[str, Any]:
        return fila.pop(0)

    async def send(message: dict[str, Any]) -> None:
        enviadas.append(message)

    scope = {"type": "http", "method": "POST", "path": "/", "headers": headers}
    asyncio.run(BodySizeLimit(app)(scope, receive, send))
    return enviadas[0]["status"], app


def test_corpo_no_limite_passa() -> None:
    corpo = b"x" * MAX_BODY_BYTES
    status, app = _chamar([(b"content-length", str(len(corpo)).encode())], [corpo])
    assert (status, app.read) == (200, MAX_BODY_BYTES)


def test_tamanho_declarado_acima_do_limite_e_recusado_sem_ler() -> None:
    status, app = _chamar(
        [(b"content-length", str(MAX_BODY_BYTES + 1).encode())], [b"x" * (MAX_BODY_BYTES + 1)]
    )
    assert (status, app.read) == (413, 0)


@pytest.mark.parametrize("valor", [b"abc", b"-1", b"1e9"])
def test_tamanho_que_nao_e_numero_e_recusado(valor: bytes) -> None:
    status, app = _chamar([(b"content-length", valor)], [b"x"])
    assert (status, app.read) == (413, 0)


def test_corpo_em_partes_sem_tamanho_para_no_limite() -> None:
    # Sem Content-Length: o limite só pode ser contado enquanto o corpo chega.
    parte = b"x" * 16 * 1024
    status, app = _chamar([], [parte] * 8)
    assert status == 413
    assert app.read <= MAX_BODY_BYTES


def test_corpo_em_partes_dentro_do_limite_passa() -> None:
    status, app = _chamar([], [b"x" * 1024] * 4)
    assert (status, app.read) == (200, 4096)


def test_websocket_e_outros_tipos_passam_direto() -> None:
    chamado = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        chamado.append(scope["type"])

    asyncio.run(BodySizeLimit(app)({"type": "lifespan"}, None, None))  # type: ignore[arg-type]
    assert chamado == ["lifespan"]
