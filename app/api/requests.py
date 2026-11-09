from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Response, status
from pydantic import AwareDatetime, BaseModel, Field, field_validator
from sqlalchemy import Engine, Row

from app.api.access import CurrentPrincipal, requires
from app.api.deps import get_engine
from app.core.inputs import SafeInput
from app.domain.enums import (
    ActorType,
    Permission,
    RequestCategory,
    RequestChannel,
    RequestStatus,
    Urgency,
)
from app.services import requests as service

router = APIRouter(prefix="/v1/requests", tags=["solicitações"])

RequestCode = Annotated[str, Path(pattern=r"^SOL-[0-9]{1,18}$")]
IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        pattern=r"^[A-Za-z0-9._:-]{1,128}$",
        description="Identifica o envio. Repetir com o mesmo conteúdo devolve a mesma solicitação.",
    ),
]

_PROBLEMS = {
    service.CreateProblem.CUSTOMER_NOT_FOUND: (
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "cliente não encontrado",
    ),
    service.CreateProblem.IDEMPOTENCY_CONFLICT: (
        status.HTTP_409_CONFLICT,
        "chave de idempotência já usada com outro conteúdo",
    ),
}


class RequestIn(SafeInput):
    customer: str = Field(pattern=r"^CLI-[0-9]{1,18}$")
    message: str = Field(min_length=1, max_length=4000)

    @field_validator("message")
    @classmethod
    def _not_blank(cls, message: str) -> str:
        if not message.strip():
            raise ValueError("a mensagem está vazia")
        return message


class RequestOut(BaseModel):
    request: str
    customer: str
    contact_email: str = Field(description="Para quem avisa o cliente. É dado pessoal.")
    channel: RequestChannel
    status: RequestStatus
    category: RequestCategory | None
    urgency: Urgency | None
    answer: str | None = Field(description="O que dizer ao cliente agora, se já houver.")
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_row(cls, row: Row[Any]) -> "RequestOut":
        return cls(
            request=row.code,
            customer=row.customer,
            contact_email=row.contact_email,
            channel=row.channel,
            status=row.status,
            category=row.category,
            urgency=row.urgency,
            answer=service.customer_answer(row),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


def _channel(principal: CurrentPrincipal) -> RequestChannel:
    # Do tipo de credencial, nunca do corpo: quem chama não escolhe por onde diz ter chegado.
    if principal.actor.type is ActorType.SERVICE:
        return RequestChannel.N8N
    return RequestChannel.DASHBOARD


@router.post("", status_code=status.HTTP_202_ACCEPTED)
@requires(Permission.REQUESTS_CREATE)
def create_request(
    body: RequestIn,
    idempotency_key: IdempotencyKey,
    principal: CurrentPrincipal,
    engine: Annotated[Engine, Depends(get_engine)],
    response: Response,
) -> RequestOut:
    """Aceita e põe na fila. O agente trata depois, no worker: a resposta sai em
    `GET /v1/requests/{code}`."""
    result = service.create_request(
        engine,
        actor=principal.actor,
        channel=_channel(principal),
        customer_code=body.customer,
        message=body.message,
        idempotency_key=idempotency_key,
    )
    if result.problem is not None:
        http_status, detail = _PROBLEMS[result.problem]
        raise HTTPException(status_code=http_status, detail=detail)
    assert result.request is not None  # noqa: S101 - sem problema, o serviço devolve a linha
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return RequestOut.from_row(result.request)


@router.get("")
@requires(Permission.REQUESTS_READ)
def list_requests(
    engine: Annotated[Engine, Depends(get_engine)],
    situation: Annotated[list[RequestStatus] | None, Query(alias="status")] = None,
    updated_after: AwareDatetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[RequestOut]:
    rows = service.list_requests(
        engine, statuses=situation or (), updated_after=updated_after, limit=limit
    )
    return [RequestOut.from_row(row) for row in rows]


@router.get("/{code}")
@requires(Permission.REQUESTS_READ)
def get_request(code: RequestCode, engine: Annotated[Engine, Depends(get_engine)]) -> RequestOut:
    row = service.get_request(engine, code)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="solicitação não encontrada"
        )
    return RequestOut.from_row(row)
