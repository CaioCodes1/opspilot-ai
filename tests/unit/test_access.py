"""A guarda global, sem banco: nada escuta na porta 1, então qualquer leitura falharia."""

import logging

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from app.api.access import CurrentPrincipal, public, requires
from app.core.config import Settings
from app.core.security import issue_access_token
from app.domain.access import ROLE_PERMISSIONS, SERVICE_SCOPES
from app.domain.enums import Permission, UserRole
from app.main import create_app
from tests.conftest import JWT_SECRET

BANCO_FORA_DO_AR = "postgresql+psycopg://usuario:senha-secreta@127.0.0.1:1/opspilot"
SETTINGS = Settings(
    _env_file=None, database_url=BANCO_FORA_DO_AR, jwt_secret=JWT_SECRET, environment="test"
)

# As únicas rotas abertas. Rota pública nova precisa entrar aqui, de propósito.
ROTAS_PUBLICAS = {("get", "/health"), ("get", "/health/live"), ("post", "/v1/auth/login")}


def _app() -> FastAPI:
    return create_app(SETTINGS)


def test_nenhuma_rota_abre_sem_credencial_alem_das_listadas() -> None:
    # Caixa-preta, pelo que a API de fato expõe. Sobrevive ao FastAPI mudar por dentro:
    # `app.routes` já não lista as rotas incluídas por `include_router`.
    client = TestClient(_app())
    caminhos = _app().openapi()["paths"]
    protegidas = 0
    for caminho, operacoes in caminhos.items():
        for metodo in operacoes:
            if (metodo, caminho) in ROTAS_PUBLICAS:
                continue
            url = caminho.replace("{code}", "CHV-1")
            resposta = client.request(metodo, url)
            assert resposta.status_code == 401, f"{metodo} {caminho}"
            protegidas += 1
    assert protegidas >= 4


def test_rota_sem_regra_declarada_nega_em_vez_de_abrir(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = _app()
    router = APIRouter()

    @router.get("/esquecida")
    def esquecida() -> dict[str, str]:
        return {"segredo": "exposto"}

    app.include_router(router)

    with caplog.at_level(logging.ERROR):
        resposta = TestClient(app).get("/esquecida")
    assert resposta.status_code == 403
    assert "exposto" not in resposta.text
    assert "esquecida" in caplog.text


def test_rota_criada_direto_no_app_tambem_passa_pela_guarda() -> None:
    app = _app()

    @app.get("/direta")
    def direta() -> dict[str, str]:
        return {"segredo": "exposto"}

    assert TestClient(app).get("/direta").status_code == 403


def test_rota_publica_que_pede_o_autor_recebe_401_e_nao_um_autor_vazio() -> None:
    app = _app()

    @app.get("/incoerente")
    @public
    def incoerente(principal: CurrentPrincipal) -> dict[str, str]:
        return {"autor": principal.actor.id}

    assert TestClient(app).get("/incoerente").status_code == 401


def test_rota_publica_ignora_cabecalho_lixo() -> None:
    client = TestClient(_app())
    cabecalhos = {"Authorization": "Bearer lixo", "X-API-Key": "lixo"}
    assert client.get("/health/live", headers=cabecalhos).status_code == 200


def test_rota_com_regra_e_sem_credencial_nao_chega_a_tocar_no_banco() -> None:
    # Com o banco fora, a resposta é 401 e não 503: a recusa veio antes de qualquer leitura.
    app = _app()

    @app.get("/protegida")
    @requires(Permission.AUDIT_READ)
    def protegida() -> None:
        raise AssertionError("não deveria ter chegado aqui")

    assert TestClient(app).get("/protegida").status_code == 401


def test_com_banco_fora_token_valido_recebe_503_e_nao_acesso() -> None:
    client = TestClient(_app())
    token = issue_access_token("USU-1", SETTINGS)
    resposta = client.get("/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resposta.status_code == 503
    assert "senha-secreta" not in resposta.text


def test_com_banco_fora_chave_recebe_503_e_nao_acesso() -> None:
    client = TestClient(_app())
    resposta = client.get("/v1/auth/me", headers={"X-API-Key": "opk_" + "a" * 43})
    assert resposta.status_code == 503


def test_com_banco_fora_login_recebe_503_sem_vazar_credencial(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        resposta = TestClient(_app()).post(
            "/v1/auth/login", json={"email": "a@b.example", "password": "senha-do-usuario"}
        )
    assert resposta.status_code == 503
    assert resposta.json() == {"detail": "serviço indisponível"}
    for segredo in ("senha-secreta", "senha-do-usuario", "usuario:"):
        assert segredo not in resposta.text
        assert segredo not in caplog.text


def test_erro_de_validacao_nao_devolve_a_entrada() -> None:
    resposta = TestClient(_app()).post(
        "/v1/auth/login", json={"email": "a@b.example", "password": ""}
    )
    assert resposta.status_code == 422
    for erro in resposta.json()["detail"]:
        assert set(erro) == {"loc", "msg", "type"}


def test_nome_de_campo_gigante_nao_volta_inteiro_na_resposta() -> None:
    # 30 mil caracteres: grande, mas dentro do limite do corpo, para a validação rodar de verdade.
    resposta = TestClient(_app()).post(
        "/v1/auth/login", json={"a" * 30_000: 1, "email": "a@b.example", "password": "x"}
    )
    assert resposta.status_code == 422
    assert len(resposta.content) < 2000


def test_todo_papel_tem_permissoes_definidas() -> None:
    assert set(ROLE_PERMISSIONS) == set(UserRole)


def test_so_o_aprovador_financeiro_pode_decidir() -> None:
    assert {
        papel
        for papel, permissoes in ROLE_PERMISSIONS.items()
        if Permission.APPROVALS_DECIDE in permissoes
    } == {UserRole.FINANCIAL_APPROVER}


def test_escopos_de_servico_sao_so_os_de_solicitacao() -> None:
    assert SERVICE_SCOPES == {Permission.REQUESTS_CREATE, Permission.REQUESTS_READ}
