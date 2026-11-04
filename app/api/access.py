"""A autorização de toda rota, por uma dependência global.

Cada rota declara sua regra com `@public`, `@authenticated` ou `@requires(...)`. Quem não
declara nada recebe 403: esquecer a proteção vira um erro visível, não uma rota aberta.

O `Principal` fica em `request.state`, que é um objeto mutável compartilhado com a rota, e
não num `ContextVar`, cujo valor morreria ao atravessar o threadpool do FastAPI.
"""

import logging
from collections.abc import Callable
from enum import Enum
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.api.deps import get_engine, get_settings
from app.domain.access import Principal
from app.domain.enums import AuditAction, Permission
from app.services.audit import record_action
from app.services.auth import principal_from_api_key, principal_from_token

logger = logging.getLogger(__name__)


class Access(Enum):
    PUBLIC = "public"
    AUTHENTICATED = "authenticated"


_RULES: dict[Callable[..., Any], Access | Permission] = {}


def public[F: Callable[..., Any]](endpoint: F) -> F:
    _RULES[endpoint] = Access.PUBLIC
    return endpoint


def authenticated[F: Callable[..., Any]](endpoint: F) -> F:
    _RULES[endpoint] = Access.AUTHENTICATED
    return endpoint


def requires[F: Callable[..., Any]](permission: Permission) -> Callable[[F], F]:
    def register(endpoint: F) -> F:
        _RULES[endpoint] = permission
        return endpoint

    return register


# auto_error=False: quem responde 401 é a guarda abaixo. Rota pública não pode falhar por
# causa de um cabeçalho malformado. Declaradas aqui, aparecem no botão "Authorize" do /docs.
_bearer = HTTPBearer(auto_error=False, description="Token obtido em /v1/auth/login")
_api_key = APIKeyHeader(name="X-API-Key", auto_error=False, description="Chave de serviço")


def _unauthenticated() -> HTTPException:
    # Sempre o mesmo corpo. Dizer "expirado" ou "revogado" ajudaria só a quem está testando.
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="não autenticado",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _forbidden() -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="sem permissão")


def _authenticate(
    request: Request, bearer: HTTPAuthorizationCredentials | None, api_key: str | None
) -> Principal:
    # Duas credenciais na mesma requisição não têm uso legítimo, e escolher uma delas
    # abriria espaço para divergência entre o que foi conferido e o que foi usado.
    if bearer is not None and api_key is not None:
        raise _unauthenticated()
    principal = None
    if bearer is not None:
        principal = principal_from_token(
            get_engine(request), get_settings(request), bearer.credentials
        )
    elif api_key is not None:
        principal = principal_from_api_key(get_engine(request), api_key)
    if principal is None:
        raise _unauthenticated()
    return principal


def enforce_access(
    request: Request,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    api_key: Annotated[str | None, Depends(_api_key)],
) -> None:
    rule = _RULES.get(request.scope["endpoint"])
    if rule is None:
        logger.error("rota sem regra de acesso declarada: %s", request.scope["endpoint"].__name__)
        raise _forbidden()
    if rule is Access.PUBLIC:
        return
    principal = _authenticate(request, bearer, api_key)
    request.state.principal = principal
    if isinstance(rule, Permission) and rule not in principal.permissions:
        with get_engine(request).begin() as connection:
            record_action(
                connection,
                actor=principal.actor,
                action=AuditAction.ACCESS_DENIED,
                entity_type="permission",
                entity_id=rule.value,
            )
        raise _forbidden()


def current_principal(request: Request) -> Principal:
    """Quem está chamando. Sem `Principal`, a resposta é 401, nunca um autor vazio."""
    principal: Principal | None = getattr(request.state, "principal", None)
    if principal is None:
        raise _unauthenticated()
    return principal


CurrentPrincipal = Annotated[Principal, Depends(current_principal)]
