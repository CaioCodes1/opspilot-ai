"""Usuários de demonstração: senha aleatória, mostrada uma vez, nunca guardada em claro."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.db.demo_users import DEMO_USERS, ensure_demo_users
from app.domain.enums import UserRole

pytestmark = pytest.mark.integration


def test_ciclo_completo_dos_usuarios_de_demonstracao(
    admin_engine: Engine, client: TestClient
) -> None:
    # Uma função só: as etapas dependem do estado que a anterior deixou no banco.
    criados = ensure_demo_users(admin_engine)
    assert {usuario.role for usuario in criados} == set(UserRole)
    senhas = [usuario.password for usuario in criados]
    assert all(senhas)
    assert len(set(senhas)) == len(senhas)

    emails = [email for _, email, _ in DEMO_USERS]
    with admin_engine.connect() as conexao:
        linhas = conexao.execute(
            text(
                "SELECT email, password_hash, is_active FROM users WHERE email = ANY(:e) "
                "ORDER BY email"
            ),
            {"e": emails},
        ).all()
        trilha = conexao.execute(
            text("SELECT string_agg(to_jsonb(a)::text, ' ') FROM action_history a")
        ).scalar_one()
    assert len(linhas) == len(DEMO_USERS)
    assert all(linha.password_hash.startswith("$argon2id$") for linha in linhas)
    for senha in senhas:
        assert not any(senha in linha.password_hash for linha in linhas)
        assert senha not in trilha
    for email in emails:
        assert email not in trilha

    # A senha mostrada entra de verdade, pelo login da API.
    primeiro = criados[0]
    resposta = client.post(
        "/v1/auth/login", json={"email": primeiro.email, "password": primeiro.password}
    )
    assert resposta.status_code == 200

    # Rodar de novo não troca senha nem duplica ninguém.
    repetidos = ensure_demo_users(admin_engine)
    assert [usuario.password for usuario in repetidos] == [None] * len(DEMO_USERS)
    assert (
        client.post(
            "/v1/auth/login", json={"email": primeiro.email, "password": primeiro.password}
        ).status_code
        == 200
    )

    # Só a redefinição explícita troca, e a senha antiga deixa de valer.
    redefinidos = ensure_demo_users(admin_engine, reset_passwords=True)
    novo = redefinidos[0]
    assert novo.password and novo.password != primeiro.password
    assert (
        client.post(
            "/v1/auth/login", json={"email": primeiro.email, "password": primeiro.password}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/v1/auth/login", json={"email": novo.email, "password": novo.password}
        ).status_code
        == 200
    )
