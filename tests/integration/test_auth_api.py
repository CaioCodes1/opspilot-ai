"""Login e tokens contra o banco real, incluindo as recusas e as entradas hostis."""

import base64
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.core.config import Settings
from app.core.security import JWT_ALGORITHM, issue_access_token
from app.domain.enums import Permission
from tests.conftest import JWT_SECRET
from tests.integration.conftest import (
    ADMIN,
    INATIVO,
    LEITOR,
    MUTAVEL,
    OPERADOR,
    USER_PASSWORD,
    rota_da_sonda,
)

pytestmark = pytest.mark.integration

ME = "/v1/auth/me"
LOGIN = "/v1/auth/login"
RECUSA_401 = {"detail": "não autenticado"}


def _claims(**extra: object) -> dict[str, object]:
    agora = datetime.now(UTC)
    return {
        "sub": ADMIN.code,
        "iss": "opspilot",
        "aud": "opspilot-api",
        "iat": agora,
        "exp": agora + timedelta(minutes=10),
        **extra,
    }


def _sem(*nomes: str) -> dict[str, object]:
    return {nome: valor for nome, valor in _claims().items() if nome not in nomes}


def _assinado(claims: dict[str, object], segredo: str = JWT_SECRET) -> str:
    return jwt.encode(claims, segredo, algorithm=JWT_ALGORITHM)


def _segmento(dados: dict[str, object]) -> str:
    return base64.urlsafe_b64encode(json.dumps(dados).encode()).rstrip(b"=").decode()


def _payload_adulterado(_: Settings) -> str:
    # Assinado como leitor; o conteúdo é trocado para administrador, e a assinatura é mantida.
    cabecalho, _corpo, assinatura = _assinado(_claims(sub=LEITOR.code)).split(".")
    corpo = _segmento({**_claims(), "iat": 0, "exp": 9999999999})
    return f"{cabecalho}.{corpo}.{assinatura}"


def _assinatura_adulterada(_: Settings) -> str:
    cabecalho, corpo, assinatura = _assinado(_claims()).split(".")
    trocado = "A" if assinatura[5] != "A" else "B"
    return f"{cabecalho}.{corpo}.{assinatura[:5]}{trocado}{assinatura[6:]}"


def _algoritmo_none(_: Settings) -> str:
    # O ataque clássico: dizer no cabeçalho que o token não tem assinatura.
    cabecalho = _segmento({"alg": "none", "typ": "JWT"})
    corpo = _segmento({**_claims(), "iat": 0, "exp": 9999999999})
    return f"{cabecalho}.{corpo}."


def _expirado(settings: Settings) -> str:
    return issue_access_token(ADMIN.code, settings, now=datetime.now(UTC) - timedelta(hours=1))


TOKENS_RECUSADOS: dict[str, Callable[[Settings], str]] = {
    "expirado": _expirado,
    "payload_adulterado": _payload_adulterado,
    "assinatura_adulterada": _assinatura_adulterada,
    "algoritmo_none": _algoritmo_none,
    "outro_segredo": lambda _: _assinado(_claims(), "outro-segredo-com-tamanho-suficiente-aqui"),
    "outro_algoritmo": lambda _: jwt.encode(_claims(), JWT_SECRET * 2, algorithm="HS512"),
    "sem_exp": lambda _: _assinado(_sem("exp")),
    "sem_sub": lambda _: _assinado(_sem("sub")),
    "sem_iat": lambda _: _assinado(_sem("iat")),
    "outra_audiencia": lambda _: _assinado(_claims(aud="outro-sistema")),
    "outro_emissor": lambda _: _assinado(_claims(iss="outro-sistema")),
    "usuario_inexistente": lambda _: _assinado(_claims(sub="USU-99999999")),
    "sub_fora_do_formato": lambda _: _assinado(_claims(sub="admin@teste.example")),
    "sub_com_nul": lambda _: _assinado(_claims(sub="USU-9004\x00")),
    "sub_com_sql": lambda _: _assinado(_claims(sub="USU-9004' OR '1'='1")),
    "lixo": lambda _: "isto.nao.e-um-token",
    "so_pontuacao": lambda _: "...!!!---",
    "200_kb": lambda _: "a" * 200_000,
    "base64_de_lixo": lambda _: "/////.+++++.=====",
}


def test_token_valido_passa(client: TestClient, api_settings: Settings) -> None:
    # O controle: sem ele, todos os testes de recusa poderiam passar por outro motivo.
    token = issue_access_token(ADMIN.code, api_settings)
    resposta = client.get(ME, headers={"Authorization": f"Bearer {token}"})
    assert resposta.status_code == 200
    assert resposta.json()["actor_id"] == ADMIN.code
    assert resposta.json()["actor_type"] == "user"
    assert resposta.json()["role"] == "admin"


@pytest.mark.parametrize("nome", list(TOKENS_RECUSADOS))
def test_token_invalido_recebe_401_sem_explicacao(
    client: TestClient, api_settings: Settings, nome: str
) -> None:
    token = TOKENS_RECUSADOS[nome](api_settings)
    resposta = client.get(ME, headers={"Authorization": f"Bearer {token}"})
    assert resposta.status_code == 401
    assert resposta.json() == RECUSA_401
    assert resposta.headers["www-authenticate"] == "Bearer"


def test_token_recusado_nao_passa_nem_na_rota_com_permissao(
    client: TestClient, api_settings: Settings
) -> None:
    token = _expirado(api_settings)
    resposta = client.get(
        rota_da_sonda(Permission.API_KEYS_MANAGE), headers={"Authorization": f"Bearer {token}"}
    )
    assert resposta.status_code == 401


@pytest.mark.parametrize(
    "cabecalho", ["", "Bearer", "Bearer ", "Basic YWRtaW46YWRtaW4=", "token-sem-esquema"]
)
def test_cabecalho_authorization_malformado_recebe_401(client: TestClient, cabecalho: str) -> None:
    resposta = client.get(ME, headers={"Authorization": cabecalho})
    assert resposta.status_code == 401
    assert resposta.json() == RECUSA_401


def test_sem_credencial_recebe_401(client: TestClient) -> None:
    assert client.get(ME).status_code == 401


def test_usuario_desativado_perde_o_acesso_na_hora(client: TestClient, auth_header) -> None:
    # O token dele é válido e está no prazo. Quem barra é a releitura do banco.
    assert client.get(ME, headers=auth_header(INATIVO)).status_code == 401


def test_token_antigo_nao_mantem_um_papel_perdido(
    client: TestClient, auth_header, admin_engine: Engine
) -> None:
    cabecalho = auth_header(MUTAVEL)
    rota = rota_da_sonda(Permission.API_KEYS_MANAGE)
    assert client.get(rota, headers=cabecalho).status_code == 200
    with admin_engine.begin() as conexao:
        conexao.execute(
            text("UPDATE users SET role = 'viewer' WHERE number = :n"), {"n": MUTAVEL.number}
        )
    try:
        assert client.get(rota, headers=cabecalho).status_code == 403
    finally:
        with admin_engine.begin() as conexao:
            conexao.execute(
                text("UPDATE users SET role = 'admin' WHERE number = :n"), {"n": MUTAVEL.number}
            )


def test_login_devolve_token_que_funciona_e_nao_carrega_papel(client: TestClient) -> None:
    resposta = client.post(LOGIN, json={"email": OPERADOR.email, "password": USER_PASSWORD})
    assert resposta.status_code == 200
    assert resposta.headers["cache-control"] == "no-store"
    corpo = resposta.json()
    assert corpo["token_type"] == "bearer"
    assert corpo["expires_in"] == 15 * 60
    claims = jwt.decode(corpo["access_token"], options={"verify_signature": False})
    assert claims["sub"] == OPERADOR.code
    assert "role" not in claims
    me = client.get(ME, headers={"Authorization": f"Bearer {corpo['access_token']}"})
    assert me.json()["role"] == "operator"


def test_email_nao_diferencia_maiusculas(client: TestClient) -> None:
    resposta = client.post(LOGIN, json={"email": OPERADOR.email.upper(), "password": USER_PASSWORD})
    assert resposta.status_code == 200


def test_toda_falha_de_login_responde_igual(client: TestClient) -> None:
    respostas = [
        client.post(LOGIN, json={"email": email, "password": senha})
        for email, senha in [
            ("ninguem@teste.example", USER_PASSWORD),
            (OPERADOR.email, "senha-errada"),
            (INATIVO.email, USER_PASSWORD),
        ]
    ]
    assert {r.status_code for r in respostas} == {401}
    assert len({r.text for r in respostas}) == 1
    assert respostas[0].json() == {"detail": "credenciais inválidas"}


@pytest.mark.parametrize(
    "corpo",
    [
        {"email": "nul\x00@teste.example", "password": "segredo-hostil"},
        {"email": "alguem@teste.example", "password": "segredo\x00hostil"},
        {"email": "a" * 200_000, "password": "segredo-hostil"},
        {"email": "alguem@teste.example", "password": "segredo-hostil" + "a" * 200_000},
        {"email": "", "password": "segredo-hostil"},
        {"email": "alguem@teste.example", "password": ""},
        {"email": 123, "password": "segredo-hostil"},
        {"email": "alguem@teste.example", "password": None},
        {"email": "alguem@teste.example", "password": "segredo-hostil", "role": "admin"},
        {"password": "segredo-hostil"},
    ],
    ids=[
        "nul_email",
        "nul_senha",
        "email_200kb",
        "senha_200kb",
        "email_vazio",
        "senha_vazia",
        "email_numero",
        "senha_nula",
        "campo_extra",
        "sem_email",
    ],
)
def test_login_com_corpo_hostil_e_recusado_sem_ecoar(client: TestClient, corpo: dict) -> None:
    resposta = client.post(LOGIN, json=corpo)
    # Os de 200 KB nem chegam à validação: o limite do corpo recusa antes (413).
    assert resposta.status_code == (413 if len(str(corpo)) > 100_000 else 422)
    assert "segredo" not in resposta.text
    assert len(resposta.content) < 2000


@pytest.mark.parametrize(
    "bruto",
    [
        b'{"email":"a@teste.example","password":"\\ud800"}',
        b'{"email":"\\ud800@teste.example","password":"x"}',
    ],
    ids=["substituto_na_senha", "substituto_no_email"],
)
def test_metade_de_um_par_substituto_nao_vira_500(client: TestClient, bruto: bytes) -> None:
    # Python aceita o texto, mas ele não tem codificação em UTF-8: sem a validação,
    # o Argon2 e o driver do banco levantariam UnicodeEncodeError.
    resposta = client.post(LOGIN, content=bruto, headers={"Content-Type": "application/json"})
    assert resposta.status_code == 422


@pytest.mark.parametrize(
    "bruto",
    [
        '{"email":"josé@teste.example","password":"senhá"}'.encode("latin-1"),
        b"\xff\xfe\x00\x01",
        b"{",
        b"[]",
        b"null",
    ],
    ids=["latin1", "binario", "json_cortado", "lista", "nulo"],
)
def test_corpo_que_nao_e_o_esperado_nao_vira_500(client: TestClient, bruto: bytes) -> None:
    resposta = client.post(LOGIN, content=bruto, headers={"Content-Type": "application/json"})
    assert resposta.status_code in {400, 422}


@pytest.mark.parametrize(
    ("email", "senha"),
    [
        ("!!!", "???"),
        ("...---...", "...---..."),
        ("🙂@teste.example", "🙂"),
        ("' OR '1'='1", "' OR '1'='1"),
        ("%%%", "%"),
    ],
    ids=["pontuacao", "pontuacao_2", "emoji", "sql", "curinga"],
)
def test_login_com_texto_estranho_e_so_uma_credencial_errada(
    client: TestClient, email: str, senha: str
) -> None:
    resposta = client.post(LOGIN, json={"email": email, "password": senha})
    assert resposta.status_code == 401
    assert resposta.json() == {"detail": "credenciais inválidas"}
