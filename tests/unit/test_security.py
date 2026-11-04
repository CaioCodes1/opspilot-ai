from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest

from app.core import security
from app.core.config import Settings
from app.core.security import (
    decode_access_token,
    generate_api_key,
    hash_api_key,
    hash_password,
    issue_access_token,
    verify_password,
)
from tests.conftest import JWT_SECRET

SETTINGS = Settings(
    _env_file=None,
    database_url="postgresql+psycopg://u:s@127.0.0.1:1/d",
    jwt_secret=JWT_SECRET,
)


def test_senha_vira_hash_argon2id_e_com_sal() -> None:
    primeiro = hash_password("a-mesma-senha")
    assert primeiro.startswith("$argon2id$")
    assert "a-mesma-senha" not in primeiro
    assert primeiro != hash_password("a-mesma-senha")


def test_verifica_a_senha_certa_e_recusa_a_errada() -> None:
    guardado = hash_password("correta")
    assert verify_password(guardado, "correta") is True
    assert verify_password(guardado, "errada") is False


@pytest.mark.parametrize("guardado", ["", "nao-e-um-hash", "$argon2id$quebrado"])
def test_hash_corrompido_recusa_sem_erro(guardado: str) -> None:
    assert verify_password(guardado, "qualquer") is False


def test_usuario_inexistente_gasta_o_mesmo_trabalho(monkeypatch: pytest.MonkeyPatch) -> None:
    # Medir o tempo seria um teste instável. O que dá para provar é que o Argon2 roda.
    original = security._hasher
    chamadas: list[str] = []

    class Espiao:
        def verify(self, guardado: str, senha: str) -> Any:
            chamadas.append(guardado)
            return original.verify(guardado, senha)

    monkeypatch.setattr(security, "_hasher", Espiao())
    assert verify_password(None, "qualquer") is False
    assert chamadas == [security._DUMMY_HASH]


def test_nem_a_senha_do_hash_falso_abre_um_usuario_inexistente(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conhecida = hash_password("descoberta")
    monkeypatch.setattr(security, "_DUMMY_HASH", conhecida)
    assert verify_password(None, "descoberta") is False


def test_token_ida_e_volta() -> None:
    assert decode_access_token(issue_access_token("USU-1", SETTINGS), SETTINGS) == "USU-1"


def test_token_vence_no_prazo_configurado() -> None:
    agora = datetime.now(UTC)
    token = issue_access_token("USU-1", SETTINGS, now=agora)
    claims = jwt.decode(token, options={"verify_signature": False})
    assert claims["exp"] - claims["iat"] == 15 * 60
    # Um instante antes de vencer ainda vale; passado o prazo, não.
    margem = timedelta(minutes=14, seconds=50)
    assert decode_access_token(issue_access_token("USU-1", SETTINGS, now=agora - margem), SETTINGS)
    vencido = issue_access_token("USU-1", SETTINGS, now=agora - timedelta(minutes=15, seconds=1))
    assert decode_access_token(vencido, SETTINGS) is None


def test_token_nao_carrega_nada_alem_do_necessario() -> None:
    claims = jwt.decode(issue_access_token("USU-1", SETTINGS), options={"verify_signature": False})
    assert set(claims) == {"sub", "iss", "aud", "iat", "exp"}


def test_token_acima_do_limite_nem_e_decodificado() -> None:
    assert decode_access_token("a" * 2049, SETTINGS) is None


def test_chave_gerada_tem_256_bits_e_formato_reconhecivel() -> None:
    gerada = generate_api_key()
    assert gerada.raw.startswith("opk_")
    assert len(gerada.raw) == 47
    assert gerada.prefix == gerada.raw[:12]
    assert hash_api_key(gerada.raw) == gerada.hash
    assert gerada.raw not in gerada.hash


def test_duas_chaves_nunca_sao_iguais() -> None:
    assert generate_api_key().raw != generate_api_key().raw


@pytest.mark.parametrize(
    "valor",
    ["", "opk_", "opk_" + "é" * 43, "opk_" + "a" * 42 + "\n", "\x00", "OPK_" + "a" * 43],
    ids=["vazia", "prefixo", "acento", "quebra_de_linha", "nul", "maiuscula"],
)
def test_fora_do_formato_nao_gera_hash(valor: str) -> None:
    assert hash_api_key(valor) is None
