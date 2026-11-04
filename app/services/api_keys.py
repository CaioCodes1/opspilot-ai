"""Criação e revogação de chaves de serviço. Toda mudança entra na auditoria na mesma transação."""

from collections.abc import Collection, Sequence
from datetime import datetime

from sqlalchemy import Engine, Row, func, insert, select, update

from app.core.security import generate_api_key
from app.db.models import ApiKey
from app.domain.access import Actor
from app.domain.enums import AuditAction, Permission
from app.services.audit import record_action

ApiKeyRow = Row[str, str, str, list[str], datetime, datetime | None]

_ENTITY_TYPE = "api_key"
_VISIBLE = (
    ApiKey.code,
    ApiKey.name,
    ApiKey.key_prefix,
    ApiKey.scopes,
    ApiKey.created_at,
    ApiKey.revoked_at,
)


def create_api_key(
    engine: Engine, *, actor: Actor, name: str, scopes: Collection[Permission]
) -> tuple[ApiKeyRow, str]:
    """Devolve a linha e a chave em claro. Depois daqui, ninguém recupera a chave."""
    generated = generate_api_key()
    scope_values = sorted(scope.value for scope in scopes)
    with engine.begin() as connection:
        row = connection.execute(
            insert(ApiKey)
            .values(
                name=name,
                key_hash=generated.hash,
                key_prefix=generated.prefix,
                scopes=scope_values,
            )
            .returning(*_VISIBLE)
        ).one()
        record_action(
            connection,
            actor=actor,
            action=AuditAction.API_KEY_CREATED,
            entity_type=_ENTITY_TYPE,
            entity_id=row.code,
            details={"scopes": scope_values},
        )
    return row, generated.raw


def list_api_keys(engine: Engine) -> Sequence[ApiKeyRow]:
    with engine.connect() as connection:
        return connection.execute(select(*_VISIBLE).order_by(ApiKey.number)).all()


def revoke_api_key(engine: Engine, *, actor: Actor, code: str) -> ApiKeyRow | None:
    """Revogar de novo não muda a data nem grava outro registro. `None`: a chave não existe."""
    with engine.begin() as connection:
        revoked = connection.execute(
            update(ApiKey)
            .where(ApiKey.code == code, ApiKey.revoked_at.is_(None))
            .values(revoked_at=func.now())
            .returning(*_VISIBLE)
        ).first()
        if revoked is None:
            return connection.execute(select(*_VISIBLE).where(ApiKey.code == code)).first()
        record_action(
            connection,
            actor=actor,
            action=AuditAction.API_KEY_REVOKED,
            entity_type=_ENTITY_TYPE,
            entity_id=code,
        )
        return revoked
