from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import Engine

from app.api.access import CurrentPrincipal, authenticated, public
from app.api.deps import get_engine, get_settings
from app.core.config import Settings
from app.core.inputs import SafeInput
from app.core.security import PasswordCheckBusyError
from app.domain.enums import ActorType, Permission, UserRole
from app.services import auth as auth_service

router = APIRouter(prefix="/v1/auth", tags=["autenticação"])


class LoginRequest(SafeInput):
    email: str = Field(min_length=3, max_length=254)
    # SecretStr: um repr acidental num log não mostra a senha.
    password: SecretStr = Field(min_length=1, max_length=1024)


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - é o tipo do token, não um segredo
    expires_in: int


class MeResponse(BaseModel):
    actor_type: ActorType
    actor_id: str
    role: UserRole | None
    permissions: list[Permission]


@router.post("/login")
@public
def login(
    body: LoginRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    settings: Annotated[Settings, Depends(get_settings)],
    response: Response,
) -> TokenResponse:
    try:
        token = auth_service.login(engine, settings, body.email, body.password.get_secret_value())
    except PasswordCheckBusyError:
        # Fila de verificações cheia: é a máquina se protegendo, não uma senha errada.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="muitas tentativas de login agora; tente de novo em instantes",
            headers={"Retry-After": "5"},
        ) from None
    if token is None:
        # A mesma resposta para e-mail inexistente, senha errada e usuário inativo.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="credenciais inválidas",
            headers={"WWW-Authenticate": "Bearer"},
        )
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(access_token=token, expires_in=settings.access_token_minutes * 60)


@router.get("/me")
@authenticated
def me(principal: CurrentPrincipal) -> MeResponse:
    return MeResponse(
        actor_type=principal.actor.type,
        actor_id=principal.actor.id,
        role=principal.role,
        permissions=sorted(principal.permissions),
    )
