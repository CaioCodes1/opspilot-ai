"""A entrada das solicitações e a leitura delas, pela API real, como o n8n vai usar."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.agent.loop import AgentLimits
from app.agent.worker import process_next_run
from app.db import service_key
from app.llm.fake import FakeLLM
from tests.integration.conftest import ADMIN, APROVADOR, LEITOR, OPERADOR

pytestmark = pytest.mark.integration

URL = "/v1/requests"


def _chave(valor: str) -> dict[str, str]:
    return {"X-API-Key": valor}


@pytest.fixture
def n8n(criar_chave) -> dict[str, str]:  # type: ignore[no-untyped-def]
    """O cabeçalho que o n8n manda: chave de serviço com os dois escopos."""
    return _chave(criar_chave("requests:create", "requests:read", nome="n8n")["key"])


def _enviar(
    client: TestClient,
    cabecalho: dict[str, str],
    mensagem: str = "O portão da garagem não fecha.",
    *,
    cliente: str = "CLI-1001",
    chave: str | None = None,
) -> Any:
    return client.post(
        URL,
        json={"customer": cliente, "message": mensagem},
        headers={**cabecalho, "Idempotency-Key": chave or uuid.uuid4().hex},
    )


def _linha(engine: Engine, sql: str, **parametros: Any) -> Any:
    with engine.connect() as conexao:
        return conexao.execute(text(sql), parametros).one()


def test_n8n_cria_solicitacao_e_ela_entra_na_fila(
    client: TestClient, n8n: dict[str, str], admin_engine: Engine
) -> None:
    resposta = _enviar(client, n8n)

    assert resposta.status_code == 202, resposta.text
    corpo = resposta.json()
    assert corpo["request"].startswith("SOL-")
    assert (corpo["customer"], corpo["channel"], corpo["status"]) == ("CLI-1001", "n8n", "received")
    assert corpo["answer"] is None
    gravada = _linha(
        admin_engine,
        "SELECT r.channel, r.message, ar.status AS fila, "
        "(SELECT count(*) FROM agent_runs WHERE request_id = r.id) AS execucoes "
        "FROM requests r JOIN agent_runs ar ON ar.request_id = r.id WHERE r.code = :c",
        c=corpo["request"],
    )
    assert tuple(gravada) == ("n8n", "O portão da garagem não fecha.", "queued", 1)
    autor = _linha(
        admin_engine,
        "SELECT actor_type, details ->> 'channel' AS canal FROM action_history "
        "WHERE action = 'request.created' AND entity_id = :c",
        c=corpo["request"],
    )
    assert tuple(autor) == ("service", "n8n")


def test_operador_cria_pelo_painel(client: TestClient, auth_header) -> None:
    resposta = _enviar(client, auth_header(OPERADOR))
    assert resposta.status_code == 202
    assert resposta.json()["channel"] == "dashboard"


def test_repetir_o_envio_devolve_a_mesma_solicitacao(
    client: TestClient, n8n: dict[str, str], admin_engine: Engine
) -> None:
    # O n8n caiu depois de enviar e mandou de novo: não pode virar um segundo atendimento.
    chave = uuid.uuid4().hex
    primeira = _enviar(client, n8n, chave=chave)
    segunda = _enviar(client, n8n, chave=chave)

    assert (primeira.status_code, segunda.status_code) == (202, 200)
    assert segunda.json()["request"] == primeira.json()["request"]
    execucoes = _linha(
        admin_engine,
        "SELECT count(*) FROM agent_runs ar JOIN requests r ON r.id = ar.request_id "
        "WHERE r.code = :c",
        c=primeira.json()["request"],
    )[0]
    assert execucoes == 1


def test_mesma_chave_com_outro_conteudo_e_recusada(client: TestClient, n8n: dict[str, str]) -> None:
    chave = uuid.uuid4().hex
    assert _enviar(client, n8n, "Primeira mensagem", chave=chave).status_code == 202
    resposta = _enviar(client, n8n, "Outra mensagem", chave=chave)
    assert resposta.status_code == 409


def test_mesma_chave_para_outro_cliente_e_outra_solicitacao(
    client: TestClient, n8n: dict[str, str]
) -> None:
    # A chave é única por cliente: dois condomínios podem gerar o mesmo identificador.
    chave = uuid.uuid4().hex
    um = _enviar(client, n8n, cliente="CLI-1001", chave=chave)
    outro = _enviar(client, n8n, cliente="CLI-1002", chave=chave)
    assert (um.status_code, outro.status_code) == (202, 202)
    assert um.json()["request"] != outro.json()["request"]


def test_cliente_inexistente_e_recusado(client: TestClient, n8n: dict[str, str]) -> None:
    resposta = _enviar(client, n8n, cliente="CLI-999999")
    assert resposta.status_code == 422
    assert resposta.json()["detail"] == "cliente não encontrado"


@pytest.mark.parametrize(
    ("corpo", "chave"),
    [
        ({"customer": "CLI-1001", "message": "   "}, "k1"),
        ({"customer": "CLI-1001", "message": "x" * 4001}, "k2"),
        ({"customer": "CLI-1001", "message": "a\x00b"}, "k3"),
        ({"customer": "1001", "message": "oi"}, "k4"),
        ({"customer": "CLI-1001", "message": "oi", "channel": "dashboard"}, "k5"),
        ({"customer": "CLI-1001", "message": "oi"}, "com espaco"),
        ({"customer": "CLI-1001", "message": "oi"}, "x" * 129),
    ],
)
def test_entrada_hostil_e_recusada(
    client: TestClient, n8n: dict[str, str], corpo: dict[str, str], chave: str
) -> None:
    resposta = client.post(URL, json=corpo, headers={**n8n, "Idempotency-Key": chave})
    assert resposta.status_code == 422


def test_sem_chave_de_idempotencia_e_recusada(client: TestClient, n8n: dict[str, str]) -> None:
    resposta = client.post(URL, json={"customer": "CLI-1001", "message": "oi"}, headers=n8n)
    assert resposta.status_code == 422


@pytest.mark.parametrize("usuario", [LEITOR, APROVADOR, ADMIN])
def test_so_quem_tem_permissao_cria(client: TestClient, auth_header, usuario) -> None:
    assert _enviar(client, auth_header(usuario)).status_code == 403


def test_chave_so_de_leitura_nao_cria(client: TestClient, criar_chave) -> None:
    so_leitura = _chave(criar_chave("requests:read")["key"])
    assert _enviar(client, so_leitura).status_code == 403


def test_sem_credencial_nao_cria_nem_le(client: TestClient) -> None:
    assert _enviar(client, {}).status_code == 401
    assert client.get(URL).status_code == 401


# Leitura.


def test_leitura_traz_a_resposta_do_agente_depois_do_worker(
    client: TestClient, n8n: dict[str, str], app_engine: Engine, admin_engine: Engine
) -> None:
    codigo = _enviar(client, n8n, "Qual a situação do chamado CH-1042?").json()["request"]
    # Só esta execução na fila: outras, deixadas por outros testes, não são deste.
    with admin_engine.begin() as conexao:
        conexao.execute(
            text(
                "UPDATE agent_runs SET status = 'failed' WHERE status = 'queued' AND request_id "
                "<> (SELECT id FROM requests WHERE code = :c)"
            ),
            {"c": codigo},
        )
    fake = FakeLLM(
        [
            {"categoria": "suporte_tecnico", "urgencia_palpite": "media", "confianca": "media"},
            {
                "acao": "finalizar",
                "desfecho": "aguardando_informacao",
                "mensagem": "Pode dizer o andar do portão?",
            },
        ]
    )
    assert process_next_run(app_engine, fake, limits=AgentLimits(max_llm_attempts=1))

    corpo = client.get(f"{URL}/{codigo}", headers=n8n).json()

    assert corpo["status"] == "awaiting_info"
    assert corpo["answer"] == "Pode dizer o andar do portão?"
    assert corpo["contact_email"]


def test_lista_filtra_por_situacao_e_por_data(client: TestClient, n8n: dict[str, str]) -> None:
    antes = datetime.now(UTC) - timedelta(seconds=1)
    criada = _enviar(client, n8n).json()["request"]

    recebidas = client.get(
        URL, params={"status": "received", "updated_after": antes.isoformat()}, headers=n8n
    )
    assert recebidas.status_code == 200
    assert criada in {item["request"] for item in recebidas.json()}
    datas = [item["updated_at"] for item in recebidas.json()]
    assert datas == sorted(datas)

    resolvidas = client.get(
        URL, params={"status": "resolved", "updated_after": antes.isoformat()}, headers=n8n
    )
    assert criada not in {item["request"] for item in resolvidas.json()}

    futuro = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert client.get(URL, params={"updated_after": futuro}, headers=n8n).json() == []


@pytest.mark.parametrize(
    "parametros",
    [{"updated_after": "2026-11-09T10:00:00"}, {"limit": "0"}, {"limit": "101"}, {"status": "x"}],
)
def test_lista_recusa_filtro_invalido(
    client: TestClient, n8n: dict[str, str], parametros: dict[str, str]
) -> None:
    # Data sem fuso seria interpretada no fuso do servidor: um cursor errado, sem erro nenhum.
    assert client.get(URL, params=parametros, headers=n8n).status_code == 422


def test_solicitacao_inexistente_ou_fora_do_formato(
    client: TestClient, n8n: dict[str, str]
) -> None:
    assert client.get(f"{URL}/SOL-999999999", headers=n8n).status_code == 404
    assert client.get(f"{URL}/CH-1042", headers=n8n).status_code == 422


def test_comando_cria_a_chave_do_n8n_e_ela_funciona(
    client: TestClient,
    test_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("OPSPILOT_MIGRATION_DATABASE_URL", test_database_url)
    monkeypatch.setattr("sys.argv", ["service_key", "--nome", "n8n-do-teste"])

    service_key.main()

    codigo, chave = capsys.readouterr().out.split()
    assert codigo.startswith("CHV-")
    cabecalho = _chave(chave)
    assert _enviar(client, cabecalho).status_code == 202
    assert client.get(URL, params={"limit": 1}, headers=cabecalho).status_code == 200
