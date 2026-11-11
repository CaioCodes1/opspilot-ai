"""Os indicadores do dashboard contra o banco real.

Nenhum teste aqui afirma um número fixo: o banco de testes acumula o que os outros testes gravam.
Cada um mede antes, grava dados conhecidos e confere a diferença, ou compara com uma consulta
escrita à parte.
"""

import statistics
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.domain.enums import UserRole
from tests.integration.conftest import LEITOR, POR_PAPEL

pytestmark = pytest.mark.integration

URL = "/v1/dashboard"


def _painel(client: TestClient, auth_header, **parametros: str) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    resposta = client.get(URL, params=parametros, headers=auth_header(LEITOR))
    assert resposta.status_code == 200, resposta.text
    corpo: dict[str, Any] = resposta.json()
    return corpo


def _solicitacao(
    admin_engine: Engine,
    situacao: str,
    *,
    canal: str = "api",
    departamento: str | None = None,
) -> uuid.UUID:
    with admin_engine.begin() as conexao:
        return conexao.execute(
            text(
                "INSERT INTO requests "
                "(customer_id, channel, message, idempotency_key, payload_hash, status, "
                "department_id) "
                "SELECT c.id, :canal, 'teste do painel', :k, 'h', :s, "
                "(SELECT id FROM departments WHERE code = :d) "
                "FROM customers c WHERE c.number = 1001 RETURNING id"
            ),
            {"canal": canal, "k": uuid.uuid4().hex, "s": situacao, "d": departamento},
        ).scalar_one()


def _execucao(
    admin_engine: Engine,
    request_id: uuid.UUID,
    *,
    segundos: float,
    falhou: bool = False,
    tokens: int = 0,
) -> None:
    with admin_engine.begin() as conexao:
        conexao.execute(
            text(
                "INSERT INTO agent_runs "
                "(request_id, status, outcome, started_at, finished_at, input_tokens) "
                "VALUES (:r, :st, :o, now(), now() + make_interval(secs => :seg), :t)"
            ),
            {
                "r": request_id,
                "st": "failed" if falhou else "completed",
                "o": None if falhou else "resolved",
                "seg": segundos,
                "t": tokens,
            },
        )


def _diferenca(antes: dict[str, int], depois: dict[str, int]) -> dict[str, int]:
    return {
        chave: depois[chave] - antes.get(chave, 0)
        for chave in depois
        if depois[chave] != antes.get(chave, 0)
    }


def test_cada_solicitacao_gravada_aparece_no_lugar_certo(
    client: TestClient, auth_header, admin_engine: Engine
) -> None:
    antes = _painel(client, auth_header)
    for situacao in ("resolved", "resolved", "awaiting_info", "failed"):
        _solicitacao(admin_engine, situacao)
    _solicitacao(admin_engine, "escalated", canal="n8n", departamento="technical")

    depois = _painel(client, auth_header)

    assert _diferenca(antes["requests_by_status"], depois["requests_by_status"]) == {
        "resolved": 2,
        "awaiting_info": 1,
        "failed": 1,
        "escalated": 1,
    }
    assert _diferenca(antes["requests_by_channel"], depois["requests_by_channel"]) == {
        "api": 4,
        "n8n": 1,
    }
    assert _diferenca(antes["escalated_by_department"], depois["escalated_by_department"]) == {
        "technical": 1
    }
    assert depois["finished"] - antes["finished"] == 5
    assert depois["resolved_without_human"] - antes["resolved_without_human"] == 2


def test_resolvida_com_aprovacao_nao_conta_como_sem_pessoa(
    client: TestClient, auth_header, admin_engine: Engine
) -> None:
    antes = _painel(client, auth_header)
    pedido = _solicitacao(admin_engine, "resolved")
    with admin_engine.begin() as conexao:
        execucao = conexao.execute(
            text("INSERT INTO agent_runs (request_id) VALUES (:r) RETURNING id"), {"r": pedido}
        ).scalar_one()
        conexao.execute(
            text(
                "INSERT INTO approvals (request_id, run_id, action, payload, payload_hash, "
                "reason, expires_at) VALUES (:r, :e, 'refund', '{}', :h, 'teste', now())"
            ),
            {"r": pedido, "e": execucao, "h": uuid.uuid4().hex},
        )

    depois = _painel(client, auth_header)

    assert depois["requests_by_status"]["resolved"] - antes["requests_by_status"]["resolved"] == 1
    assert depois["resolved_without_human"] == antes["resolved_without_human"]
    assert _diferenca(antes["approvals_by_status"], depois["approvals_by_status"]) == {"pending": 1}


def test_painel_bate_com_consulta_escrita_a_parte(
    client: TestClient, auth_header, admin_engine: Engine
) -> None:
    painel = _painel(client, auth_header)
    with admin_engine.connect() as conexao:
        por_situacao = dict(
            conexao.execute(text("SELECT status, count(*) FROM requests GROUP BY status")).all()
        )
        aprovacoes = dict(
            conexao.execute(text("SELECT status, count(*) FROM approvals GROUP BY status")).all()
        )
        recusas = dict(
            conexao.execute(
                text(
                    "SELECT details ->> 'reason', count(*) FROM action_history "
                    "WHERE action = 'agent.tool_denied' GROUP BY 1"
                )
            ).all()
        )
    assert {k: v for k, v in painel["requests_by_status"].items() if v} == por_situacao
    assert {k: v for k, v in painel["approvals_by_status"].items() if v} == aprovacoes
    assert painel["policy_denials"] == recusas


def test_tempos_das_execucoes_sao_os_do_banco(
    client: TestClient, auth_header, admin_engine: Engine
) -> None:
    # Só o que for criado daqui em diante: as execuções dos outros testes ficam de fora.
    desde = datetime.now(UTC) - timedelta(seconds=1)
    duracoes = [1.0, 2.0, 3.0, 10.0]
    for duracao in duracoes:
        _execucao(
            admin_engine, _solicitacao(admin_engine, "resolved"), segundos=duracao, tokens=100
        )
    _execucao(admin_engine, _solicitacao(admin_engine, "failed"), segundos=5.0, falhou=True)

    execucoes = _painel(client, auth_header, since=desde.isoformat())["runs"]

    todas = [*duracoes, 5.0]
    # O mesmo método do PostgreSQL (percentile_cont): interpolação linear entre os vizinhos.
    esperado = statistics.quantiles(todas, n=100, method="inclusive")
    assert (execucoes["completed"], execucoes["failed"]) == (4, 1)
    assert execucoes["duration_p50_s"] == pytest.approx(statistics.median(todas), abs=0.01)
    assert execucoes["duration_p95_s"] == pytest.approx(esperado[94], abs=0.01)
    assert execucoes["avg_tokens"] == pytest.approx(400 / 5, abs=0.1)


def test_recusa_da_politica_conta_pelo_motivo(
    client: TestClient, auth_header, admin_engine: Engine
) -> None:
    antes = _painel(client, auth_header)
    with admin_engine.begin() as conexao:
        conexao.execute(
            text(
                "INSERT INTO action_history (actor_type, actor_id, action, entity_type, entity_id, "
                "details) VALUES ('agent', 'agente', 'agent.tool_denied', 'tool', 'teste', "
                '\'{"reason": "fatura_de_outro_cliente"}\')'
            )
        )
    depois = _painel(client, auth_header)
    assert _diferenca(antes["policy_denials"], depois["policy_denials"]) == {
        "fatura_de_outro_cliente": 1
    }


def test_periodo_no_futuro_nao_conta_nada(client: TestClient, auth_header) -> None:
    futuro = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    painel = _painel(client, auth_header, since=futuro)
    assert set(painel["requests_by_status"].values()) == {0}
    assert painel["finished"] == painel["resolved_without_human"] == 0
    assert painel["runs"] == {
        "completed": 0,
        "failed": 0,
        "duration_p50_s": None,
        "duration_p95_s": None,
        "avg_tokens": None,
    }
    assert painel["policy_denials"] == {}


def test_toda_categoria_aparece_mesmo_com_zero(client: TestClient, auth_header) -> None:
    futuro = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    painel = _painel(client, auth_header, since=futuro)
    assert set(painel["requests_by_status"]) >= {"received", "resolved", "failed"}
    assert set(painel["escalated_by_department"]) == {
        "financial",
        "technical",
        "registration",
        "administrative",
    }
    assert set(painel["approvals_by_status"]) == {
        "pending",
        "approved",
        "rejected",
        "expired",
        "executed",
    }


@pytest.mark.parametrize("papel", list(UserRole))
def test_todo_papel_de_funcionario_ve_o_painel(
    client: TestClient, auth_header, papel: UserRole
) -> None:
    assert client.get(URL, headers=auth_header(POR_PAPEL[papel])).status_code == 200


def test_chave_de_servico_nao_ve_o_painel(client: TestClient, criar_chave) -> None:
    chave = criar_chave("requests:create", "requests:read")["key"]
    assert client.get(URL, headers={"X-API-Key": chave}).status_code == 403
    assert client.get(URL).status_code == 401


def test_data_sem_fuso_e_recusada(client: TestClient, auth_header) -> None:
    resposta = client.get(URL, params={"since": "2026-11-11T10:00:00"}, headers=auth_header(LEITOR))
    assert resposta.status_code == 422
