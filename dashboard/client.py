"""Fala com a API do OpsPilot. O dashboard não tem acesso ao banco: tudo o que ele mostra passou
pela autorização da API, com o papel de quem entrou.

Biblioteca padrão só, de propósito: a imagem do dashboard leva o Streamlit e mais nada.
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

API_URL = os.environ.get("OPSPILOT_API_URL", "http://127.0.0.1:8002").rstrip("/")
TIMEOUT_S = 15


class ApiError(Exception):
    """`status` 0 quer dizer que a API nem respondeu."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _request(
    method: str, path: str, *, token: str | None = None, body: dict[str, str] | None = None
) -> Any:
    if not API_URL.startswith(("http://", "https://")):
        raise ApiError(0, "OPSPILOT_API_URL precisa começar com http:// ou https://")
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(  # noqa: S310 - o esquema é conferido acima
        API_URL + path, data=data, method=method, headers=headers
    )
    try:
        # nosemgrep: dynamic-urllib-use-detected - o esquema é conferido acima (http/https)
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        # O corpo do erro não é mostrado: pode repetir o que foi digitado.
        raise ApiError(error.code, f"a API respondeu {error.code}") from None
    except (urllib.error.URLError, OSError):
        raise ApiError(0, "a API não respondeu") from None


def login(email: str, password: str) -> str:
    response = _request("POST", "/v1/auth/login", body={"email": email, "password": password})
    return str(response["access_token"])


def dashboard(token: str, since: datetime | None) -> dict[str, Any]:
    query = "" if since is None else "?" + urllib.parse.urlencode({"since": since.isoformat()})
    response: dict[str, Any] = _request("GET", f"/v1/dashboard{query}", token=token)
    return response
