from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator


class SafeInput(BaseModel):
    """Base de todo corpo de requisição.

    O Pydantic aceita NUL e metade de um par substituto (`"\\ud800"` em JSON), e os dois
    viram erro 500 mais à frente: o PostgreSQL não guarda NUL, e o substituto não tem
    codificação em UTF-8, nem para o driver do banco nem para o Argon2.
    """

    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def _reject_unstorable_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            if "\x00" in value:
                raise ValueError("o texto contém um caractere NUL")
            try:
                value.encode()
            except UnicodeEncodeError as exc:
                raise ValueError("o texto não é Unicode válido") from exc
        return value
