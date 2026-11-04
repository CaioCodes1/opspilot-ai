from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from tests.conftest import JWT_SECRET

URL = "postgresql+psycopg://usuario:senha-secreta@127.0.0.1:5435/opspilot"


def build(**overrides: str) -> Settings:
    # _env_file=None: o resultado não pode depender do .env de quem roda o teste.
    return Settings(_env_file=None, **{"database_url": URL, "jwt_secret": JWT_SECRET, **overrides})


def test_sem_url_do_banco_a_aplicacao_nao_sobe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPSPILOT_DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=None, jwt_secret=JWT_SECRET)


def test_sem_segredo_do_jwt_a_aplicacao_nao_sobe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPSPILOT_JWT_SECRET", raising=False)
    with pytest.raises(ValidationError, match="jwt_secret"):
        Settings(_env_file=None, database_url=URL)


def test_segredo_curto_e_recusado_sem_ecoar_o_valor() -> None:
    with pytest.raises(ValidationError, match="32") as erro:
        build(jwt_secret="segredo-curto-demais")
    assert "segredo-curto-demais" not in str(erro.value)


def test_valor_de_exemplo_do_env_nao_sobe() -> None:
    # Quem copia o .env.example sem trocar o segredo descobre na hora, não em produção.
    exemplo = Path(__file__).parents[2] / ".env.example"
    linha = next(
        linha
        for linha in exemplo.read_text(encoding="utf-8").splitlines()
        if linha.startswith("OPSPILOT_JWT_SECRET=")
    )
    with pytest.raises(ValidationError, match="32"):
        build(jwt_secret=linha.split("=", 1)[1])


def test_senha_e_segredo_nao_aparecem_no_repr() -> None:
    texto = repr(build())
    assert "senha-secreta" not in texto
    assert JWT_SECRET not in texto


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


@pytest.mark.parametrize("minutos", ["0", "61", "-1"])
def test_prazo_do_token_fora_do_limite_e_recusado(minutos: str) -> None:
    with pytest.raises(ValidationError):
        build(access_token_minutes=minutos)
