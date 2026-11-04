import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, MetaData, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, MappedColumn, mapped_column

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
