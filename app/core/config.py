from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuração lida do ambiente, com o `.env` como apoio em desenvolvimento.

    `database_url` não tem valor padrão de propósito: sem ela a aplicação não
    sobe, em vez de procurar um banco que não é o certo.
    """

    model_config = SettingsConfigDict(
        env_prefix="OPSPILOT_",
        env_file=".env",
        extra="ignore",
        # O erro de validação repete a entrada: sem isto, uma URL mal configurada
        # escreveria a senha do banco no log ao tentar subir. SecretStr não cobre.
        hide_input_in_errors=True,
    )

    environment: Literal["development", "test", "production"] = "development"
    # SecretStr: a URL carrega a senha, e assim ela não aparece em repr nem em log.
    database_url: SecretStr

    @field_validator("database_url")
    @classmethod
    def _exige_driver_psycopg(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("a URL do banco deve começar com postgresql+psycopg://")
        return value

    @property
    def docs_enabled(self) -> bool:
        return self.environment != "production"
