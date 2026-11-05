from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Engine

from app.api.access import CurrentPrincipal, requires
from app.api.deps import get_engine
from app.core.inputs import SafeInput
from app.domain.access import SERVICE_SCOPES
from app.domain.enums import Permission
from app.services import api_keys as service

router = APIRouter(prefix="/v1/api-keys", tags=["chaves de serviço"])

# O código é o único texto vindo do caminho que chega ao banco. Fora do formato, nem chega.
KeyCode = Annotated[str, Path(pattern=r"^CHV-[0-9]{1,18}$")]


class ApiKeyCreate(SafeInput):
    name: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._:-]*$")
    scopes: list[Permission] = Field(min_length=1, max_length=len(SERVICE_SCOPES))

    @field_validator("scopes")
    @classmethod
    def _only_service_scopes(cls, scopes: list[Permission]) -> list[Permission]:
        if not set(scopes) <= SERVICE_SCOPES:
            raise ValueError("escopo não disponível para chave de serviço")
        return scopes


class ApiKeyOut(BaseModel):
    """Sem o hash: ele só serve para a busca, e não tem por que sair do banco."""

    model_config = ConfigDict(from_attributes=True)

    code: str
    name: str
    key_prefix: str
    scopes: list[str]
    created_at: datetime
    revoked_at: datetime | None


class ApiKeyCreated(ApiKeyOut):
    key: str = Field(description="A chave em claro. Só aparece nesta resposta.")


@router.post("", status_code=status.HTTP_201_CREATED)
@requires(Permission.API_KEYS_MANAGE)
def create_api_key(
    body: ApiKeyCreate,
    principal: CurrentPrincipal,
    engine: Annotated[Engine, Depends(get_engine)],
    response: Response,
) -> ApiKeyCreated:
    row, raw = service.create_api_key(
        engine, actor=principal.actor, name=body.name, scopes=set(body.scopes)
    )
    response.headers["Cache-Control"] = "no-store"
    return ApiKeyCreated(**ApiKeyOut.model_validate(row).model_dump(), key=raw)


@router.get("")
@requires(Permission.API_KEYS_MANAGE)
def list_api_keys(engine: Annotated[Engine, Depends(get_engine)]) -> list[ApiKeyOut]:
    return [ApiKeyOut.model_validate(row) for row in service.list_api_keys(engine)]


@router.post("/{code}/revoke")
@requires(Permission.API_KEYS_MANAGE)
def revoke_api_key(
    code: KeyCode,
    principal: CurrentPrincipal,
    engine: Annotated[Engine, Depends(get_engine)],
) -> ApiKeyOut:
    row = service.revoke_api_key(engine, actor=principal.actor, code=code)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="chave não encontrada")
    return ApiKeyOut.model_validate(row)
