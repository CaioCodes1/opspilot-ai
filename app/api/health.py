import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from app.api.access import public
from app.api.deps import get_engine

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["saúde"])


class LiveResponse(BaseModel):
    status: Literal["ok"]


class HealthResponse(BaseModel):
    status: Literal["ok", "unavailable"]
    database: Literal["ok", "unavailable"]


@router.get("/live")
@public
def live() -> LiveResponse:
    """O processo está de pé. Não toca no banco: uma queda do PostgreSQL não
    deve fazer o orquestrador matar e recriar a API em laço."""
    return LiveResponse(status="ok")


@router.get("", responses={503: {"model": HealthResponse}})
@public
def health(engine: Annotated[Engine, Depends(get_engine)], response: Response) -> HealthResponse:
    """A API consegue ler o banco agora."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        # Só o tipo do erro: a mensagem do driver pode trazer host e usuário.
        logger.error("banco indisponível: %s", type(exc).__name__)
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(status="unavailable", database="unavailable")
    return HealthResponse(status="ok", database="ok")
