"""Limite de tamanho do corpo da requisição, antes de qualquer outra coisa.

O FastAPI lê o corpo inteiro para validar, e a guarda de acesso roda depois disso: sem este limite,
qualquer um, mesmo sem credencial, faz a API guardar na memória o que mandar. O maior corpo legítimo
é uma solicitação de 4.000 caracteres (até 16 KB em UTF-8), então 64 KiB sobra.
"""

import json

from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_BYTES = 64 * 1024
_TOO_LARGE = json.dumps({"detail": "corpo grande demais"}).encode()


class BodyTooLargeError(Exception):
    pass


class BodySizeLimit:
    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None:
            # Tamanho declarado acima do limite, ou que nem é número: recusa sem ler um byte.
            if not declared.isdigit() or int(declared) > self.max_bytes:
                await _reject(send)
                return

        received = 0
        started = False

        async def counted_receive() -> Message:
            # Sem tamanho declarado (envio em partes), conta o que chega e para no limite.
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise BodyTooLargeError
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, tracked_send)
        except BodyTooLargeError:
            if not started:
                await _reject(send)


async def _reject(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(_TOO_LARGE)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": _TOO_LARGE})
