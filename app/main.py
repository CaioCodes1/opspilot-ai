import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from fastapi import Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.api import api_keys, approvals, auth, dashboard, health, requests
from app.api.access import enforce_access
from app.core.config import Settings
from app.core.limits import BodySizeLimit
from app.db.session import build_engine

logger = logging.getLogger(__name__)

_MAX_ERROR_LOCATION_LENGTH = 64


async def _validation_error(_: Request, exc: Exception) -> JSONResponse:
    """Resposta 422 sem o campo `input`, que o FastAPI inclui por padrão: ele devolveria
    a senha recusada, e proxies e clientes costumam registrar respostas de erro."""
    detail = [
        {
            # Um campo inesperado aparece aqui pelo nome, que também vem de quem chamou.
            "loc": [str(part)[:_MAX_ERROR_LOCATION_LENGTH] for part in error["loc"]],
            "msg": error["msg"],
            "type": error["type"],
        }
        for error in cast(RequestValidationError, exc).errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": detail}
    )


async def _database_unavailable(_: Request, exc: Exception) -> JSONResponse:
    # Só o tipo do erro: a mensagem do driver pode trazer host e usuário.
    logger.error("banco indisponível: %s", type(exc).__name__)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "serviço indisponível"},
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or Settings()
    engine = build_engine(resolved)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        engine.dispose()

    app = FastAPI(
        title="OpsPilot AI",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if resolved.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if resolved.docs_enabled else None,
        # Vale para toda rota, inclusive as que ainda não existem: ver app/api/access.py.
        dependencies=[Depends(enforce_access)],
    )
    app.state.engine = engine
    app.state.settings = resolved
    # O mais externo de todos: o corpo grande é recusado antes de qualquer leitura.
    app.add_middleware(BodySizeLimit)
    app.add_exception_handler(RequestValidationError, _validation_error)
    for error in (OperationalError, InterfaceError, PoolTimeoutError):
        app.add_exception_handler(error, _database_unavailable)
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(api_keys.router)
    app.include_router(approvals.router)
    app.include_router(requests.router)
    app.include_router(dashboard.router)
    return app
