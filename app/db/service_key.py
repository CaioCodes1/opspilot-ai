"""Cria a chave de serviço do n8n, com os dois escopos que ele usa.

    python -m app.db.service_key
    python -m app.db.service_key --nome n8n-teste

A chave aparece uma única vez, na saída; só o hash vai para o banco. É o mesmo que um administrador
faria por `POST /v1/api-keys`, sem precisar da senha dele: usa a credencial de dono, como os
usuários de demonstração.
"""

import argparse

from sqlalchemy import create_engine

from app.core.config import MigrationSettings
from app.domain.access import SYSTEM_ACTOR
from app.domain.enums import Permission
from app.services.api_keys import create_api_key

N8N_SCOPES = frozenset({Permission.REQUESTS_CREATE, Permission.REQUESTS_READ})


def main() -> None:
    parser = argparse.ArgumentParser(description="Cria a chave de serviço do n8n.")
    parser.add_argument("--nome", default="n8n")
    arguments = parser.parse_args()

    settings = MigrationSettings()
    engine = create_engine(settings.migration_database_url.get_secret_value())
    try:
        row, raw = create_api_key(
            engine, actor=SYSTEM_ACTOR, name=arguments.nome, scopes=N8N_SCOPES
        )
    finally:
        engine.dispose()
    print(f"{row.code} {raw}")


if __name__ == "__main__":
    main()
