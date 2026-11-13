"""O bloqueio de conta depois de senhas erradas, e o teto de verificações de senha ao mesmo tempo.

Cada teste cria a própria conta: bloquear um usuário compartilhado derrubaria os outros testes.
"""

import threading
import time
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.core import security
from app.services.auth import LOCKOUT_WINDOW, MAX_WRONG_PASSWORDS
from tests.integration.conftest import USER_PASSWORD, _password_hash

pytestmark = pytest.mark.integration

LOGIN = "/v1/auth/login"


@pytest.fixture
def conta(admin_engine: Engine) -> tuple[str, str]:
    """E-mail e código de uma conta nova, só deste teste."""
    email = f"bloqueio-{uuid.uuid4().hex[:10]}@teste.example"
    with admin_engine.begin() as conexao:
        codigo = conexao.execute(
            text(
                "INSERT INTO users (email, name, password_hash, role) "
                "VALUES (:e, 'Conta do teste de bloqueio', :h, 'viewer') RETURNING code"
            ),
            {"e": email, "h": _password_hash()},
        ).scalar_one()
    return email, codigo


def _entrar(client: TestClient, email: str, senha: str) -> Any:
    return client.post(LOGIN, json={"email": email, "password": senha})


def _motivos(admin_engine: Engine, codigo: str) -> list[str]:
    with admin_engine.connect() as conexao:
        return list(
            conexao.execute(
                text(
                    "SELECT details ->> 'reason' FROM action_history "
                    "WHERE action = 'auth.login_failed' AND entity_id = :c ORDER BY id"
                ),
                {"c": codigo},
            ).scalars()
        )


def test_depois_de_cinco_senhas_erradas_nem_a_certa_entra(
    client: TestClient, admin_engine: Engine, conta: tuple[str, str]
) -> None:
    email, codigo = conta
    for _ in range(MAX_WRONG_PASSWORDS):
        assert _entrar(client, email, "senha-errada").status_code == 401

    bloqueada = _entrar(client, email, USER_PASSWORD)

    # A mesma resposta de uma senha errada: quem tenta não descobre que a conta existe.
    assert bloqueada.status_code == 401
    assert bloqueada.json() == {"detail": "credenciais inválidas"}
    assert _motivos(admin_engine, codigo) == ["wrong_password"] * MAX_WRONG_PASSWORDS + ["locked"]


def test_quatro_erros_ainda_deixam_entrar(client: TestClient, conta: tuple[str, str]) -> None:
    email, _ = conta
    for _ in range(MAX_WRONG_PASSWORDS - 1):
        _entrar(client, email, "senha-errada")
    assert _entrar(client, email, USER_PASSWORD).status_code == 200


def test_erros_fora_da_janela_nao_contam(
    client: TestClient, admin_engine: Engine, conta: tuple[str, str]
) -> None:
    _, codigo = conta
    email = conta[0]
    # A trilha só aceita inclusão: o passado entra já com a data antiga.
    with admin_engine.begin() as conexao:
        for _ in range(MAX_WRONG_PASSWORDS):
            conexao.execute(
                text(
                    "INSERT INTO action_history "
                    "(occurred_at, actor_type, actor_id, action, entity_type, entity_id, details) "
                    "VALUES (now() - :janela - interval '1 minute', 'system', 'autenticacao', "
                    "'auth.login_failed', 'user', :c, '{\"reason\": \"wrong_password\"}')"
                ),
                {"janela": LOCKOUT_WINDOW, "c": codigo},
            )
    assert _entrar(client, email, USER_PASSWORD).status_code == 200


def test_bloqueio_de_uma_conta_nao_afeta_outra(
    client: TestClient, admin_engine: Engine, conta: tuple[str, str]
) -> None:
    email, _ = conta
    for _ in range(MAX_WRONG_PASSWORDS):
        _entrar(client, email, "senha-errada")
    outra = f"outra-{uuid.uuid4().hex[:10]}@teste.example"
    with admin_engine.begin() as conexao:
        conexao.execute(
            text(
                "INSERT INTO users (email, name, password_hash, role) "
                "VALUES (:e, 'Outra conta', :h, 'viewer')"
            ),
            {"e": outra, "h": _password_hash()},
        )
    assert _entrar(client, outra, USER_PASSWORD).status_code == 200


def test_rajada_de_logins_nunca_passa_do_teto_de_verificacoes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Cada verificação de verdade reserva 64 MiB. Aqui ela demora, para as chamadas se sobreporem.
    agora = 0
    maximo = 0
    trava = threading.Lock()
    verdadeiro = security._hasher

    class Lento:
        def verify(self, guardado: str, senha: str) -> bool:
            nonlocal agora, maximo
            with trava:
                agora += 1
                maximo = max(maximo, agora)
            time.sleep(0.2)
            with trava:
                agora -= 1
            return verdadeiro.verify(guardado, senha)

    monkeypatch.setattr(security, "_hasher", Lento())
    tentativas = [
        threading.Thread(
            target=_entrar, args=(client, f"rajada{i}@teste.example", "qualquer-senha")
        )
        for i in range(8)
    ]
    for tentativa in tentativas:
        tentativa.start()
    for tentativa in tentativas:
        tentativa.join()

    assert maximo == security.MAX_CONCURRENT_PASSWORD_CHECKS


def test_fila_cheia_responde_503_e_nao_401(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ocupado = threading.BoundedSemaphore(1)
    ocupado.acquire()
    monkeypatch.setattr(security, "_password_checks", ocupado)
    monkeypatch.setattr(security, "PASSWORD_CHECK_WAIT_SECONDS", 0.1)

    resposta = _entrar(client, "fila@teste.example", "qualquer-senha")

    assert resposta.status_code == 503
    assert resposta.headers["Retry-After"] == "5"


def test_corpo_grande_e_recusado_antes_do_login(client: TestClient, admin_engine: Engine) -> None:
    with admin_engine.connect() as conexao:
        antes = conexao.execute(
            text("SELECT count(*) FROM action_history WHERE action = 'auth.login_failed'")
        ).scalar_one()
    resposta = client.post(LOGIN, json={"email": "a@teste.example", "password": "x" * 100_000})
    assert resposta.status_code == 413
    with admin_engine.connect() as conexao:
        depois = conexao.execute(
            text("SELECT count(*) FROM action_history WHERE action = 'auth.login_failed'")
        ).scalar_one()
    # Nem chegou a virar tentativa de login.
    assert depois == antes
