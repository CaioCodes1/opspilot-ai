"""Leva o banco à última migração e dá acesso ao papel da aplicação.

    python -m app.db.migrate

A migração cria o papel sem login e sem senha, porque ela fica versionada no Git. A
senha só existe no ambiente e entra aqui, depois do esquema estar pronto.
"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import create_engine

from app.core.config import MigrationSettings
from app.db.base import APP_ROLE

_ROOT = Path(__file__).resolve().parents[2]


def alembic_config(url: str) -> Config:
    config = Config(str(_ROOT / "alembic.ini"))
    config.attributes["url"] = url
    return config


def enable_app_role(url: str, password: str) -> None:
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            statement = sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(APP_ROLE), sql.Literal(password)
            )
            connection.exec_driver_sql(statement.as_string())
    finally:
        engine.dispose()


def main() -> None:
    settings = MigrationSettings()
    if settings.app_db_password is None:
        raise SystemExit("defina OPSPILOT_APP_DB_PASSWORD para dar acesso à aplicação")
    url = settings.migration_database_url.get_secret_value()
    command.upgrade(alembic_config(url), "head")
    enable_app_role(url, settings.app_db_password.get_secret_value())


if __name__ == "__main__":
    main()
