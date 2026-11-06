from sqlalchemy import Engine, create_engine

from app.core.config import Settings, WorkerSettings

# Sem estes limites, um banco fora do ar prende a requisição até o tempo padrão
# do sistema operacional. Aqui, a falha precisa aparecer rápido e virar um 503.
CONNECT_TIMEOUT_SECONDS = 3
POOL_TIMEOUT_SECONDS = 3


def build_engine(settings: Settings | WorkerSettings) -> Engine:
    """Cria o engine. Nenhuma conexão é aberta até o primeiro uso."""
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_timeout=POOL_TIMEOUT_SECONDS,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )
