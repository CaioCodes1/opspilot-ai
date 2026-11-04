"""O que realmente ficou gravado na trilha. A armadilha do `ContextVar` só aparece aqui:
o teste precisa ler a linha do banco e conferir o autor, passando pela API inteira."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, text

from app.domain.access import Actor
from app.domain.enums import ActorType, AuditAction, Permission
from app.services.audit import record_action
from tests.integration.conftest import ADMIN, INATIVO, OPERADOR, USER_PASSWORD, rota_da_sonda

pytestmark = pytest.mark.integration

LOGIN = "/v1/auth/login"


def _ultimo_id(engine: Engine) -> int:
    with engine.connect() as conexao:
        return conexao.execute(text("SELECT coalesce(max(id), 0) FROM action_history")).scalar_one()


def _novas(engine: Engine, depois_de: int) -> list[dict[str, object]]:
    with engine.connect() as conexao:
        linhas = conexao.execute(
            text(
                "SELECT actor_type, actor_id, action, entity_type, entity_id, details "
                "FROM action_history WHERE id > :i ORDER BY id"
            ),
            {"i": depois_de},
        ).all()
    return [dict(linha._mapping) for linha in linhas]


def test_criacao_de_chave_grava_o_autor_real(criar_chave, admin_engine: Engine) -> None:
    antes = _ultimo_id(admin_engine)
    criada = criar_chave("requests:read")
    assert _novas(admin_engine, antes) == [
        {
            "actor_type": "user",
            "actor_id": ADMIN.code,
            "action": "api_key.created",
            "entity_type": "api_key",
            "entity_id": criada["code"],
            "details": {"scopes": ["requests:read"]},
        }
    ]


def test_revogacao_grava_o_autor_real(
    client: TestClient, criar_chave, auth_header, admin_engine: Engine
) -> None:
    criada = criar_chave("requests:read")
    antes = _ultimo_id(admin_engine)
    client.post(f"/v1/api-keys/{criada['code']}/revoke", headers=auth_header(ADMIN))
    linha = _novas(admin_engine, antes)[0]
    assert (linha["actor_id"], linha["action"]) == (ADMIN.code, "api_key.revoked")


def test_negacao_a_uma_chave_grava_o_servico_como_autor(
    client: TestClient, criar_chave, admin_engine: Engine
) -> None:
    criada = criar_chave("requests:read")
    antes = _ultimo_id(admin_engine)
    client.get(rota_da_sonda(Permission.AUDIT_READ), headers={"X-API-Key": criada["key"]})
    linha = _novas(admin_engine, antes)[0]
    assert (linha["actor_type"], linha["actor_id"]) == ("service", criada["code"])
    assert linha["action"] == "auth.access_denied"


def test_login_com_sucesso_e_auditado(client: TestClient, admin_engine: Engine) -> None:
    antes = _ultimo_id(admin_engine)
    client.post(LOGIN, json={"email": OPERADOR.email, "password": USER_PASSWORD})
    linha = _novas(admin_engine, antes)[0]
    assert (linha["actor_type"], linha["actor_id"]) == ("user", OPERADOR.code)
    assert linha["action"] == "auth.login_succeeded"


@pytest.mark.parametrize(
    ("email", "senha", "esperado_id", "motivo"),
    [
        ("ninguem@teste.example", USER_PASSWORD, "desconhecido", "unknown_user"),
        (OPERADOR.email, "senha-errada", OPERADOR.code, "wrong_password"),
        (INATIVO.email, USER_PASSWORD, INATIVO.code, "inactive_user"),
    ],
    ids=["desconhecido", "senha_errada", "inativo"],
)
def test_login_recusado_e_auditado_sem_o_email(
    client: TestClient,
    admin_engine: Engine,
    email: str,
    senha: str,
    esperado_id: str,
    motivo: str,
) -> None:
    antes = _ultimo_id(admin_engine)
    assert client.post(LOGIN, json={"email": email, "password": senha}).status_code == 401
    linha = _novas(admin_engine, antes)[0]
    assert linha["action"] == "auth.login_failed"
    assert linha["entity_id"] == esperado_id
    assert linha["details"] == {"reason": motivo}
    assert email not in str(linha)


def test_requisicao_sem_credencial_nao_enche_a_trilha(
    client: TestClient, admin_engine: Engine
) -> None:
    # A tabela só cresce: se todo 401 gravasse, qualquer anônimo a encheria de graça.
    antes = _ultimo_id(admin_engine)
    client.get("/v1/auth/me")
    client.get("/v1/auth/me", headers={"Authorization": "Bearer lixo"})
    assert _novas(admin_engine, antes) == []


def test_nada_sensivel_entra_na_trilha(
    client: TestClient, criar_chave, auth_header, admin_engine: Engine
) -> None:
    antes = _ultimo_id(admin_engine)
    senha_errada = "minha-senha-digitada-errada-123"
    email_pessoal = "alguem.real@pessoal.example"

    login = client.post(LOGIN, json={"email": OPERADOR.email, "password": USER_PASSWORD}).json()
    client.post(LOGIN, json={"email": OPERADOR.email, "password": senha_errada})
    client.post(LOGIN, json={"email": email_pessoal, "password": senha_errada})
    # A senha digitada no campo do e-mail: acontece, e não pode ir parar na trilha.
    client.post(LOGIN, json={"email": senha_errada, "password": senha_errada})
    criada = criar_chave("requests:read")
    client.post(f"/v1/api-keys/{criada['code']}/revoke", headers=auth_header(ADMIN))
    client.get(rota_da_sonda(Permission.AUDIT_READ), headers=auth_header(OPERADOR))

    with admin_engine.connect() as conexao:
        trilha = conexao.execute(
            text("SELECT string_agg(to_jsonb(a)::text, ' ') FROM action_history a WHERE id > :i"),
            {"i": antes},
        ).scalar_one()
        hash_senha = conexao.execute(
            text("SELECT password_hash FROM users WHERE number = :n"), {"n": OPERADOR.number}
        ).scalar_one()
        hash_chave = conexao.execute(
            text("SELECT key_hash FROM api_keys WHERE code = :c"), {"c": criada["code"]}
        ).scalar_one()

    # O conteúdo foi gravado: sem isto, o teste passaria com a trilha vazia.
    assert "auth.login_failed" in trilha
    assert "api_key.created" in trilha
    for segredo in (
        USER_PASSWORD,
        senha_errada,
        email_pessoal,
        OPERADOR.email,
        login["access_token"],
        criada["key"],
        criada["key_prefix"],
        hash_senha,
        hash_chave,
    ):
        assert segredo not in trilha


def test_auditoria_entra_na_mesma_transacao_de_quem_chamou(
    app_engine: Engine, admin_engine: Engine
) -> None:
    antes = _ultimo_id(admin_engine)
    with app_engine.connect() as conexao:
        transacao = conexao.begin()
        record_action(
            conexao,
            actor=Actor(ActorType.SYSTEM, "teste"),
            action=AuditAction.USER_CREATED,
            entity_type="user",
            entity_id="USU-1",
        )
        transacao.rollback()
    assert _novas(admin_engine, antes) == []


def test_papel_da_aplicacao_consegue_gravar_auditoria(app_conn: Connection) -> None:
    record_action(
        app_conn,
        actor=Actor(ActorType.AGENT, "agente"),
        action=AuditAction.ACCESS_DENIED,
        entity_type="permission",
        entity_id="audit:read",
        details={"reason": "teste", "role": "admin"},
    )
    linha = app_conn.execute(
        text("SELECT actor_type, actor_id, details FROM action_history ORDER BY id DESC LIMIT 1")
    ).one()
    assert tuple(linha) == ("agent", "agente", {"reason": "teste", "role": "admin"})
