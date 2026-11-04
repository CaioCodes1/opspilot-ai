import pytest
from sqlalchemy import Float

from app.core.config import MigrationSettings
from app.db.base import Base
from app.db.demo_users import main as demo_users_main
from app.db.models import Invoice
from app.db.seed import main as seed_main


def test_toda_chave_estrangeira_usa_restrict() -> None:
    # SET NULL e CASCADE seriam incompatíveis com o gatilho da auditoria, e a
    # política do sistema é que nada seja apagado.
    for tabela in Base.metadata.tables.values():
        for chave in tabela.foreign_keys:
            assert chave.ondelete == "RESTRICT", f"{tabela.name}.{chave.parent.name}"


def test_nenhuma_coluna_usa_float() -> None:
    for tabela in Base.metadata.tables.values():
        for coluna in tabela.columns:
            assert not isinstance(coluna.type, Float), f"{tabela.name}.{coluna.name}"


def test_valor_da_fatura_e_numeric_com_centavos() -> None:
    tipo = Invoice.__table__.c.amount.type
    assert (tipo.precision, tipo.scale) == (12, 2)


def test_seed_recusa_producao(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPSPILOT_ENVIRONMENT", "production")
    monkeypatch.setenv("OPSPILOT_MIGRATION_DATABASE_URL", "postgresql+psycopg://a:b@127.0.0.1:1/c")
    with pytest.raises(SystemExit, match="produção"):
        seed_main()


def test_usuarios_de_demonstracao_recusam_producao(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPSPILOT_ENVIRONMENT", "production")
    monkeypatch.setenv("OPSPILOT_MIGRATION_DATABASE_URL", "postgresql+psycopg://a:b@127.0.0.1:1/c")
    monkeypatch.setattr("sys.argv", ["demo_users"])
    with pytest.raises(SystemExit, match="produção"):
        demo_users_main()


def test_url_de_migracao_invalida_nao_ecoa_a_senha(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPSPILOT_MIGRATION_DATABASE_URL", "mysql://a:senha-secreta@host/c")
    with pytest.raises(ValueError, match="postgresql") as erro:
        MigrationSettings(_env_file=None)
    assert "senha-secreta" not in str(erro.value)
