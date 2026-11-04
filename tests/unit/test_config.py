import pytest
from pydantic import ValidationError

from app.core.config import Settings

URL = "postgresql+psycopg://usuario:senha-secreta@127.0.0.1:5435/opspilot"


def build(**overrides: str) -> Settings:
    # _env_file=None: o resultado não pode depender do .env de quem roda o teste.
    return Settings(_env_file=None, **{"database_url": URL, **overrides})


def test_sem_url_do_banco_a_aplicacao_nao_sobe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPSPILOT_DATABASE_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_senha_nao_aparece_no_repr() -> None:
    assert "senha-secreta" not in repr(build())


def test_url_invalida_e_recusada_sem_ecoar_o_valor() -> None:
    with pytest.raises(ValidationError) as erro:
        build(database_url="mysql://usuario:senha-secreta@host/db")
    assert "senha-secreta" not in str(erro.value)


def test_ambiente_desconhecido_e_recusado() -> None:
    with pytest.raises(ValidationError):
        build(environment="homologacao")


@pytest.mark.parametrize(
    ("environment", "esperado"),
    [("development", True), ("test", True), ("production", False)],
)
def test_documentacao_so_fora_de_producao(environment: str, esperado: bool) -> None:
    assert build(environment=environment).docs_enabled is esperado
