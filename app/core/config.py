from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "test", "production"]


def _require_psycopg(value: SecretStr) -> SecretStr:
    if not value.get_secret_value().startswith("postgresql+psycopg://"):
        raise ValueError("a URL do banco deve começar com postgresql+psycopg://")
    return value


class _OpsPilotSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OPSPILOT_",
        env_file=".env",
        extra="ignore",
        # O erro de validação repete a entrada: sem isto, uma URL mal configurada
        # escreveria a senha do banco no log ao tentar subir. SecretStr não cobre.
        hide_input_in_errors=True,
    )

    environment: Environment = "development"


class Settings(_OpsPilotSettings):
    """Configuração da API, lida do ambiente, com o `.env` como apoio em desenvolvimento.

    `database_url` não tem valor padrão de propósito: sem ela a aplicação não
    sobe, em vez de procurar um banco que não é o certo.
    """

    # SecretStr: a URL carrega a senha, e assim ela não aparece em repr nem em log.
    database_url: SecretStr

    _valida_url = field_validator("database_url")(_require_psycopg)

    @property
    def docs_enabled(self) -> bool:
        return self.environment != "production"


class MigrationSettings(_OpsPilotSettings):
    """Configuração de quem altera o esquema. A API nunca recebe estas credenciais."""

    migration_database_url: SecretStr
    app_db_password: SecretStr | None = None

    _valida_url = field_validator("migration_database_url")(_require_psycopg)
