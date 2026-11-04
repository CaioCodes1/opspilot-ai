"""Transforma uma credencial em um `Principal`. Qualquer falha devolve `None`, e quem
chama responde sempre a mesma coisa: o motivo da recusa não sai daqui."""

from sqlalchemy import Engine, select

from app.core.config import Settings
from app.core.security import (
    decode_access_token,
    hash_api_key,
    issue_access_token,
    verify_password,
)
from app.db.models import ApiKey, User
from app.domain.access import ROLE_PERMISSIONS, SERVICE_SCOPES, Actor, Principal
from app.domain.enums import ActorType, AuditAction
from app.services.audit import record_action

_AUTH_ACTOR = Actor(ActorType.SYSTEM, "autenticacao")


def login(engine: Engine, settings: Settings, email: str, password: str) -> str | None:
    """Devolve um token, ou `None`. Nenhum dos passos segura transação durante o Argon2."""
    with engine.connect() as connection:
        user = connection.execute(
            select(User.code, User.password_hash, User.is_active).where(
                User.email == email.strip().lower()
            )
        ).first()

    # Roda até para quem não existe e para quem está inativo: tempo igual em todos os casos.
    password_ok = verify_password(user.password_hash if user else None, password)

    if user is None:
        failure = "unknown_user"
    elif not password_ok:
        failure = "wrong_password"
    elif not user.is_active:
        failure = "inactive_user"
    else:
        failure = None

    # O e-mail digitado não entra na trilha: é dado pessoal, e às vezes é a senha digitada no
    # campo errado. Com o usuário conhecido, basta o código dele.
    code = user.code if user else "desconhecido"
    with engine.begin() as connection:
        if failure is None:
            record_action(
                connection,
                actor=Actor(ActorType.USER, code),
                action=AuditAction.LOGIN_SUCCEEDED,
                entity_type="user",
                entity_id=code,
            )
        else:
            record_action(
                connection,
                actor=_AUTH_ACTOR,
                action=AuditAction.LOGIN_FAILED,
                entity_type="user",
                entity_id=code,
                details={"reason": failure},
            )
    return issue_access_token(code, settings) if failure is None else None


def principal_from_token(engine: Engine, settings: Settings, token: str) -> Principal | None:
    code = decode_access_token(token, settings)
    if code is None:
        return None
    with engine.connect() as connection:
        user = connection.execute(
            select(User.code, User.role).where(User.code == code, User.is_active)
        ).first()
    if user is None:
        return None
    return Principal(
        actor=Actor(ActorType.USER, user.code),
        permissions=ROLE_PERMISSIONS[user.role],
        role=user.role,
    )


def principal_from_api_key(engine: Engine, raw_key: str) -> Principal | None:
    key_hash = hash_api_key(raw_key)
    if key_hash is None:
        return None
    with engine.connect() as connection:
        key = connection.execute(
            select(ApiKey.code, ApiKey.scopes).where(
                ApiKey.key_hash == key_hash, ApiKey.revoked_at.is_(None)
            )
        ).first()
    if key is None:
        return None
    # Interseção, não conversão direta: mesmo com um escopo indevido gravado à mão no banco,
    # a chave nunca recebe o que uma chave de serviço não pode ter.
    return Principal(
        actor=Actor(ActorType.SERVICE, key.code),
        permissions=frozenset(scope for scope in SERVICE_SCOPES if scope.value in key.scopes),
    )
