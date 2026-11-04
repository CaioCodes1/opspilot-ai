from alembic import context
from sqlalchemy import create_engine, pool

from app.core.config import MigrationSettings
from app.db import models  # noqa: F401  (registra as tabelas no metadata)
from app.db.base import Base


def _url() -> str:
    # Os testes e app.db.migrate passam a URL direto; a linha de comando usa o ambiente.
    url = context.config.attributes.get("url")
    if url:
        return str(url)
    return MigrationSettings().migration_database_url.get_secret_value()


def run_migrations() -> None:
    if context.is_offline_mode():
        raise SystemExit("o modo offline não é usado neste projeto")
    engine = create_engine(_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
