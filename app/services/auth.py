"""Transforma uma credencial em um `Principal`. Qualquer falha devolve `None`, e quem
chama responde sempre a mesma coisa: o motivo da recusa não sai daqui."""

from datetime import timedelta

from sqlalchemy import Connection, Engine, func, select

from app.core.config import Settings
from app.core.security import (
    decode_access_token,
    hash_api_key,
    issue_access_token,
    verify_password,
)
from app.db.models import ActionHistory, ApiKey, User
from app.domain.access import ROLE_PERMISSIONS, SERVICE_SCOPES, Actor, Principal
from app.domain.enums import ActorType, AuditAction
from app.services.audit import record_action

_AUTH_ACTOR = Actor(ActorType.SYSTEM, "autenticacao")

# Depois disto, a conta não entra nem com a senha certa, até a janela passar. Protege contra
# adivinhar a senha; o custo é que alguém pode bloquear a conta de outro de propósito.
MAX_WRONG_PASSWORDS = 5
LOCKOUT_WINDOW = timedelta(minutes=15)


def _locked(connection: Connection, code: str) -> bool:
    """Conta na própria trilha de auditoria: vale entre processos e reinícios, sem tabela nova."""
    recent = connection.execute(
        select(func.count()).where(
            ActionHistory.action == AuditAction.LOGIN_FAILED.value,
            ActionHistory.entity_id == code,
            ActionHistory.details["reason"].astext == "wrong_password",
            ActionHistory.occurred_at > func.now() - LOCKOUT_WINDOW,
        )
    ).scalar_one()
    return recent >= MAX_WRONG_PASSWORDS


def login(engine: Engine, settings: Settings, email: str, password: str) -> str | None:
    """Devolve um token, ou `None`. Nenhum dos passos segura transação durante o Argon2."""
    with engine.connect() as connection:
        user = connection.execute(
            select(User.code, User.password_hash, User.is_active).where(
                User.email == email.strip().lower()
            )
        ).first()
        locked = user is not None and _locked(connection, user.code)

    # Roda até para quem não existe, para quem está inativo e para a conta bloqueada: tempo igual
    # em todos os casos, e a resposta também. Só a auditoria diz qual foi o motivo.
    password_ok = verify_password(user.password_hash if user else None, password)

    if user is None:
        failure = "unknown_user"
    elif locked:
        failure = "locked"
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
