from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "test", "production"]

# HS256 usa a chave como sequência de bytes: abaixo de 32, a RFC 7518 já a considera curta.
MIN_JWT_SECRET_LENGTH = 32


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
    # Também sem padrão: um segredo padrão no código permitiria a qualquer um assinar tokens.
    jwt_secret: SecretStr
    # Curto porque não há como revogar um token emitido; o papel é relido do banco a cada
    # requisição, então desativar um usuário vale na hora, não ao fim deste prazo.
    access_token_minutes: int = Field(default=15, ge=1, le=60)

    _valida_url = field_validator("database_url")(_require_psycopg)

    @field_validator("jwt_secret")
    @classmethod
    def _require_long_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_JWT_SECRET_LENGTH:
            raise ValueError(f"o segredo do JWT precisa de {MIN_JWT_SECRET_LENGTH}+ caracteres")
        return value

    @property
    def docs_enabled(self) -> bool:
        return self.environment != "production"


class LLMSettings(_OpsPilotSettings):
    """Como falar com o modelo. Nenhum campo é segredo: o Ollama é local e não tem credencial."""

    # 127.0.0.1, nunca localhost: no Windows, localhost tenta IPv6 antes e perde tempo a cada
    # conexão. De dentro de um contêiner, o endereço é http://host.docker.internal:11434.
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:7b"
    ollama_embedding_model: str = "bge-m3"
    # Carregar o modelo do disco leva de 57 s a 2 min 10 s. A contagem recomeça a cada chamada.
    ollama_keep_alive: str = "1h"
    # 4096 economizaria só 0,2 GB, e o histórico do agente cresce a cada passo (docs/spike.md).
    ollama_num_ctx: int = Field(default=8192, ge=2048)
    llm_connect_timeout_s: float = Field(default=2.0, gt=0)
    # Cabe uma carga a frio, se o modelo tiver sido descarregado entre duas chamadas.
    llm_request_timeout_s: float = Field(default=180.0, gt=0)
    llm_warm_up_timeout_s: float = Field(default=300.0, gt=0)
    llm_max_attempts: int = Field(default=2, ge=1, le=5)

    @field_validator("ollama_url")
    @classmethod
    def _reject_localhost(cls, value: str) -> str:
        if "localhost" in value.lower():
            raise ValueError("use http://127.0.0.1 em vez de localhost")
        return value


class WorkerSettings(LLMSettings):
    """O que o worker precisa: o banco e o modelo. Sem o segredo do JWT, que ele não usa."""

    database_url: SecretStr

    _valida_url = field_validator("database_url")(_require_psycopg)


class MigrationSettings(_OpsPilotSettings):
    """Configuração de quem altera o esquema. A API nunca recebe estas credenciais."""

    migration_database_url: SecretStr
    app_db_password: SecretStr | None = None

    _valida_url = field_validator("migration_database_url")(_require_psycopg)
