import uuid
from collections.abc import Callable, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, Dialect, Enum, MetaData, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.orm import DeclarativeBase, MappedColumn, mapped_column
from sqlalchemy.types import UserDefinedType

# Papel sem superusuário usado pela API e pelo worker. As migrações rodam com outro.
APP_ROLE = "opspilot_app"

_NAMING = {
    "pk": "pk_%(table_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=_NAMING)


class Vector(UserDefinedType[Sequence[float]]):
    """A coluna `vector` do pgvector. Para o banco, o valor é um texto como `[0.1,0.2]`, e estas
    poucas linhas bastam: não compensa uma dependência a mais só para isso."""

    cache_ok = True

    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    def get_col_spec(self, **_: Any) -> str:
        return f"vector({self.dimensions})"

    def bind_processor(self, dialect: Dialect) -> Callable[[Sequence[float] | None], str | None]:
        def process(value: Sequence[float] | None) -> str | None:
            return None if value is None else f"[{','.join(repr(float(v)) for v in value)}]"

        return process


# Sem isto, o `alembic check` não reconhece a coluna ao ler o banco e não a compara com o modelo.
ischema_names["vector"] = Vector


def enum_type(enum: type[StrEnum], name: str) -> Enum:
    """Texto com CHECK, não ENUM do Postgres: acrescentar um valor é uma migração
    comum, enquanto um ENUM nativo não permite remover valores."""
    return Enum(
        enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=lambda e: [member.value for member in e],
    )


def uuid_pk() -> MappedColumn[uuid.UUID]:
    # uuidv7 é nativo no PostgreSQL 18: ordena por tempo, o que faz bem ao índice.
    return mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.uuidv7())


def created_at() -> MappedColumn[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


def updated_at() -> MappedColumn[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
