"""Grava na trilha de auditoria.

O autor é um parâmetro obrigatório, nunca um `ContextVar`: o valor definido dentro de uma
dependência do FastAPI morre no threadpool, e a trilha sairia com o autor nulo, sem erro.

A proteção contra dado pessoal é uma lista do que pode entrar, não uma lista do que é
proibido: ninguém consegue enumerar todo formato de CPF, telefone ou token. Uma chave nova
em `details` é uma decisão explícita, que passa por aqui.
"""

import re
import uuid
from collections.abc import Mapping

from sqlalchemy import Connection, insert

from app.db.models import ActionHistory
from app.domain.access import Actor
from app.domain.enums import AuditAction

_ENTITY_TYPE = re.compile(r"[a-z_]{1,64}")
_ENTITY_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
# Minúsculas, sem espaço nem "@": cabe um motivo ou um papel; não cabe um e-mail, uma frase,
# nem um JWT ou uma chave, que têm maiúsculas.
_DETAIL_TEXT = re.compile(r"[a-z0-9_:.-]{1,64}")
_ALLOWED_DETAILS = frozenset(
    {"channel", "decision", "department", "operation", "reason", "role", "scopes", "status"}
)

DetailValue = str | int | bool | list[str]


class AuditRejectedError(ValueError):
    """Quem chamou tentou gravar algo que não pode entrar na trilha. É defeito de código."""


def _validated_text(value: str, field: str) -> str:
    if not _DETAIL_TEXT.fullmatch(value):
        raise AuditRejectedError(f"valor fora do formato permitido em {field}")
    return value


def _validated_details(details: Mapping[str, DetailValue]) -> dict[str, DetailValue]:
    clean: dict[str, DetailValue] = {}
    for key, value in details.items():
        if key not in _ALLOWED_DETAILS:
            raise AuditRejectedError(f"chave não permitida na auditoria: {key!r}")
        match value:
            case str():
                clean[key] = _validated_text(value, key)
            case bool() | int():
                clean[key] = value
            case list():
                clean[key] = [_validated_text(item, key) for item in value]
            case _:
                raise AuditRejectedError(f"tipo não permitido em {key!r}")
    return clean


def record_action(
    connection: Connection,
    *,
    actor: Actor,
    action: AuditAction,
    entity_type: str,
    entity_id: str,
    request_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
    details: Mapping[str, DetailValue] | None = None,
) -> None:
    """Grava na transação de quem chamou: a ação e o registro dela entram juntos ou nenhum."""
    if not _ENTITY_TYPE.fullmatch(entity_type):
        raise AuditRejectedError("entity_type fora do formato permitido")
    if not _ENTITY_ID.fullmatch(entity_id):
        raise AuditRejectedError("entity_id fora do formato permitido")
    connection.execute(
        insert(ActionHistory).values(
            actor_type=actor.type,
            actor_id=actor.id,
            action=AuditAction(action).value,
            entity_type=entity_type,
            entity_id=entity_id,
            request_id=request_id,
            run_id=run_id,
            details=_validated_details(details or {}),
        )
    )
