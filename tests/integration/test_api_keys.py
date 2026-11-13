"""Chaves de serviço pela API real: guardadas como hash, com escopo, revogáveis."""

import hashlib

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.domain.enums import Permission
from tests.integration.conftest import ADMIN, rota_da_sonda

pytestmark = pytest.mark.integration

ME = "/v1/auth/me"


def _chave(valor: str) -> dict[str, str]:
    return {"X-API-Key": valor}


def test_chave_em_claro_nao_fica_no_banco(criar_chave, admin_engine: Engine) -> None:
    criada = criar_chave("requests:read")
    bruta = criada["key"]
    with admin_engine.connect() as conexao:
        linha = conexao.execute(
            text("SELECT to_jsonb(k)::text AS tudo, key_hash FROM api_keys k WHERE code = :c"),
            {"c": criada["code"]},
        ).one()
    assert bruta not in linha.tudo
    assert linha.key_hash == hashlib.sha256(bruta.encode()).hexdigest()
    # O prefixo é só para reconhecer a chave: não dá para reconstruí-la a partir dele.
    assert len(criada["key_prefix"]) == 12
    assert bruta.startswith(criada["key_prefix"])


def test_chave_aparece_uma_vez_so(client: TestClient, criar_chave, auth_header) -> None:
    criada = criar_chave("requests:read")
    lista = client.get("/v1/api-keys", headers=auth_header(ADMIN))
    assert lista.status_code == 200
    assert criada["code"] in [item["code"] for item in lista.json()]
    assert criada["key"] not in lista.text
    assert "key_hash" not in lista.text


def test_o_hash_do_banco_nao_serve_de_chave(client: TestClient, criar_chave) -> None:
    # Quem vazar o banco tem os hashes, e eles não podem abrir a porta.
    criada = criar_chave("requests:read")
    roubado = hashlib.sha256(criada["key"].encode()).hexdigest()
    assert client.get(ME, headers=_chave(roubado)).status_code == 401
    assert client.get(ME, headers=_chave(criada["key_prefix"])).status_code == 401


def test_chave_autentica_como_servico(client: TestClient, criar_chave) -> None:
    criada = criar_chave("requests:read")
    corpo = client.get(ME, headers=_chave(criada["key"])).json()
    assert corpo["actor_type"] == "service"
    assert corpo["actor_id"] == criada["code"]
    assert corpo["role"] is None
    assert corpo["permissions"] == ["requests:read"]


def test_escopo_limita_a_chave(client: TestClient, criar_chave) -> None:
    cabecalho = _chave(criar_chave("requests:read")["key"])
    assert client.get(rota_da_sonda(Permission.REQUESTS_READ), headers=cabecalho).status_code == 200
    assert (
        client.get(rota_da_sonda(Permission.REQUESTS_CREATE), headers=cabecalho).status_code == 403
    )


@pytest.mark.parametrize(
    "permissao",
    [
        Permission.APPROVALS_DECIDE,
        Permission.APPROVALS_READ,
        Permission.API_KEYS_MANAGE,
        Permission.AUDIT_READ,
        Permission.DASHBOARD_READ,
    ],
)
def test_chave_com_todos_os_escopos_nao_alcanca_o_resto(
    client: TestClient, criar_chave, permissao: Permission
) -> None:
    cabecalho = _chave(criar_chave("requests:read", "requests:create")["key"])
    assert client.get(rota_da_sonda(permissao), headers=cabecalho).status_code == 403


def test_chave_nao_cria_outra_chave(client: TestClient, criar_chave) -> None:
    resposta = client.post(
        "/v1/api-keys",
        json={"name": "filha", "scopes": ["requests:read"]},
        headers=_chave(criar_chave("requests:read", "requests:create")["key"]),
    )
    assert resposta.status_code == 403


@pytest.mark.parametrize(
    "escopo", ["api_keys:manage", "approvals:decide", "audit:read", "dashboard:read"]
)
def test_administrador_nao_cria_chave_com_escopo_de_funcionario(
    client: TestClient, auth_header, escopo: str
) -> None:
    resposta = client.post(
        "/v1/api-keys",
        json={"name": "indevida", "scopes": [escopo]},
        headers=auth_header(ADMIN),
    )
    assert resposta.status_code == 422


@pytest.mark.parametrize(
    "corpo",
    [
        {"name": "sem escopo", "scopes": []},
        {"name": "escopo falso", "scopes": ["tudo"]},
        {"name": "x" * 200_000, "scopes": ["requests:read"]},
        {"name": "nul\x00", "scopes": ["requests:read"]},
        {"name": "!!!", "scopes": ["requests:read"]},
        {"name": "ok", "scopes": ["requests:read\x00"]},
        {"name": "ok", "scopes": ["requests:read"] * 500},
    ],
    ids=[
        "sem_escopo",
        "escopo_falso",
        "nome_200kb",
        "nome_nul",
        "so_pontuacao",
        "escopo_nul",
        "escopo_repetido",
    ],
)
def test_criacao_com_corpo_hostil_e_recusada(
    client: TestClient, auth_header, corpo: dict[str, object]
) -> None:
    resposta = client.post("/v1/api-keys", json=corpo, headers=auth_header(ADMIN))
    # O de 200 KB nem chega à validação: o limite do corpo recusa antes (413).
    assert resposta.status_code == (413 if len(str(corpo)) > 100_000 else 422)


def test_chave_revogada_para_de_funcionar_na_hora(
    client: TestClient, criar_chave, auth_header
) -> None:
    criada = criar_chave("requests:read")
    cabecalho = _chave(criada["key"])
    assert client.get(ME, headers=cabecalho).status_code == 200

    resposta = client.post(f"/v1/api-keys/{criada['code']}/revoke", headers=auth_header(ADMIN))
    assert resposta.status_code == 200
    assert resposta.json()["revoked_at"] is not None

    recusada = client.get(ME, headers=cabecalho)
    assert recusada.status_code == 401
    assert recusada.json() == {"detail": "não autenticado"}
    assert client.get(rota_da_sonda(Permission.REQUESTS_READ), headers=cabecalho).status_code == 401


def test_revogar_de_novo_nao_muda_a_data_nem_a_auditoria(
    client: TestClient, criar_chave, auth_header, admin_engine: Engine
) -> None:
    criada = criar_chave("requests:read")
    rota = f"/v1/api-keys/{criada['code']}/revoke"
    primeira = client.post(rota, headers=auth_header(ADMIN)).json()
    segunda = client.post(rota, headers=auth_header(ADMIN)).json()
    assert primeira["revoked_at"] == segunda["revoked_at"]
    with admin_engine.connect() as conexao:
        registros = conexao.execute(
            text(
                "SELECT count(*) FROM action_history "
                "WHERE action = 'api_key.revoked' AND entity_id = :c"
            ),
            {"c": criada["code"]},
        ).scalar_one()
    assert registros == 1


def test_revogar_chave_inexistente_da_404(client: TestClient, auth_header) -> None:
    resposta = client.post("/v1/api-keys/CHV-99999999/revoke", headers=auth_header(ADMIN))
    assert resposta.status_code == 404


@pytest.mark.parametrize(
    "codigo",
    ["CHV-1%00", "nao-e-codigo", "CHV-", "CHV-1'%20OR%20'1'='1", "é", "!!!", "CHV-" + "9" * 5000],
    ids=["nul", "texto", "sem_numero", "sql", "acento", "pontuacao", "gigante"],
)
def test_codigo_hostil_no_caminho_nao_chega_ao_banco(
    client: TestClient, auth_header, codigo: str
) -> None:
    resposta = client.post(f"/v1/api-keys/{codigo}/revoke", headers=auth_header(ADMIN))
    assert resposta.status_code == 422


@pytest.mark.parametrize(
    "valor",
    [
        "",
        "opk_",
        "opk_" + "a" * 42,
        "opk_" + "a" * 44,
        "opk_" + "!" * 43,
        "a" * 200_000,
        "opk_" + "a" * 200_000,
        "!!!",
    ],
    ids=["vazia", "so_prefixo", "curta", "longa", "pontuacao", "200kb", "200kb_prefixo", "lixo"],
)
def test_chave_fora_do_formato_recebe_401(client: TestClient, valor: str) -> None:
    resposta = client.get(ME, headers=_chave(valor))
    assert resposta.status_code == 401
    assert resposta.json() == {"detail": "não autenticado"}


def test_chave_no_formato_certo_mas_inexistente_recebe_401(client: TestClient) -> None:
    assert client.get(ME, headers=_chave("opk_" + "a" * 43)).status_code == 401


def test_duas_credenciais_juntas_sao_recusadas(
    client: TestClient, criar_chave, auth_header
) -> None:
    # Cada uma, sozinha, é válida.
    cabecalhos = {**_chave(criar_chave("requests:read")["key"]), **auth_header(ADMIN)}
    assert client.get(ME, headers=cabecalhos).status_code == 401
