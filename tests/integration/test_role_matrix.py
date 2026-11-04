"""Acesso negado por papel, passando pela API e pelo banco reais.

A tabela está escrita à mão, e não importada de `ROLE_PERMISSIONS`: um teste que copia o
código confirma qualquer erro que o código tenha.
"""

from itertools import product

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.domain.enums import Permission, UserRole
from tests.integration.conftest import POR_PAPEL, rota_da_sonda

pytestmark = pytest.mark.integration

ESPERADO = {
    UserRole.OPERATOR: {"requests:create", "requests:read", "dashboard:read"},
    UserRole.FINANCIAL_APPROVER: {
        "requests:read",
        "dashboard:read",
        "approvals:read",
        "approvals:decide",
    },
    UserRole.VIEWER: {"requests:read", "dashboard:read"},
    UserRole.ADMIN: {
        "requests:read",
        "dashboard:read",
        "approvals:read",
        "api_keys:manage",
        "audit:read",
    },
}


@pytest.mark.parametrize(("papel", "permissao"), list(product(UserRole, Permission)))
def test_cada_papel_so_alcanca_o_que_a_tabela_permite(
    client: TestClient, auth_header, papel: UserRole, permissao: Permission
) -> None:
    usuario = POR_PAPEL[papel]
    resposta = client.get(rota_da_sonda(permissao), headers=auth_header(usuario))
    if permissao.value in ESPERADO[papel]:
        assert resposta.status_code == 200
        # A identidade chegou à rota, que roda no threadpool.
        assert resposta.json() == {"actor_id": usuario.code}
    else:
        assert resposta.status_code == 403
        assert resposta.json() == {"detail": "sem permissão"}


def test_administrador_nao_decide_aprovacao_financeira(client: TestClient, auth_header) -> None:
    # Separação de funções: quem controla os acessos não aprova dinheiro.
    resposta = client.get(
        rota_da_sonda(Permission.APPROVALS_DECIDE), headers=auth_header(POR_PAPEL[UserRole.ADMIN])
    )
    assert resposta.status_code == 403


def test_so_o_aprovador_financeiro_decide_aprovacao(client: TestClient, auth_header) -> None:
    quem_pode = [
        papel
        for papel, usuario in POR_PAPEL.items()
        if client.get(
            rota_da_sonda(Permission.APPROVALS_DECIDE), headers=auth_header(usuario)
        ).status_code
        == 200
    ]
    assert quem_pode == [UserRole.FINANCIAL_APPROVER]


@pytest.mark.parametrize("papel", [UserRole.OPERATOR, UserRole.FINANCIAL_APPROVER, UserRole.VIEWER])
def test_so_o_administrador_gerencia_chaves_na_rota_real(
    client: TestClient, auth_header, admin_engine: Engine, papel: UserRole
) -> None:
    cabecalho = auth_header(POR_PAPEL[papel])
    with admin_engine.connect() as conexao:
        antes = conexao.execute(text("SELECT count(*) FROM api_keys")).scalar_one()
    corpo = {"name": "tentativa", "scopes": ["requests:read"]}
    assert client.post("/v1/api-keys", json=corpo, headers=cabecalho).status_code == 403
    assert client.get("/v1/api-keys", headers=cabecalho).status_code == 403
    assert client.post("/v1/api-keys/CHV-10000/revoke", headers=cabecalho).status_code == 403
    with admin_engine.connect() as conexao:
        depois = conexao.execute(text("SELECT count(*) FROM api_keys")).scalar_one()
    assert depois == antes


def test_negacao_fica_na_auditoria_com_o_autor(
    client: TestClient, auth_header, admin_engine: Engine
) -> None:
    usuario = POR_PAPEL[UserRole.VIEWER]
    with admin_engine.connect() as conexao:
        ultimo = conexao.execute(text("SELECT coalesce(max(id), 0) FROM action_history")).scalar()
    assert (
        client.get(rota_da_sonda(Permission.AUDIT_READ), headers=auth_header(usuario)).status_code
        == 403
    )
    with admin_engine.connect() as conexao:
        linha = conexao.execute(
            text(
                "SELECT actor_type, actor_id, action, entity_type, entity_id FROM action_history "
                "WHERE id > :u"
            ),
            {"u": ultimo},
        ).one()
    assert tuple(linha) == ("user", usuario.code, "auth.access_denied", "permission", "audit:read")
