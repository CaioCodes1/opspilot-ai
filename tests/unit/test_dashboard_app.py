"""O painel desenha o que a API devolve, e só isso.

A API aqui é falsa e devolve números sorteados a cada teste: se algum valor do painel estivesse
escrito à mão, ou fosse calculado errado, o sorteio não bateria. O teste com a API e o banco de
verdade está em tests/integration/test_dashboard_real.py.
"""

import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from dashboard import app as painel
from dashboard import client

ARQUIVO = str(Path(__file__).resolve().parents[2] / "dashboard" / "app.py")


def _sorteio(semente: int) -> dict[str, Any]:
    sorte = random.Random(semente)  # noqa: S311 - sorteio de teste, não segredo

    def contagens(chaves: list[str]) -> dict[str, int]:
        return {chave: sorte.randint(0, 500) for chave in chaves}

    por_situacao = contagens(list(painel.STATUS))
    return {
        "generated_at": "2026-11-11T12:00:00+00:00",
        "since": None,
        "requests_by_status": por_situacao,
        "requests_by_channel": contagens(list(painel.CHANNEL)),
        "finished": sorte.randint(1, 900),
        "resolved_without_human": sorte.randint(0, 300),
        "escalated_by_department": contagens(list(painel.DEPARTMENT)),
        "approvals_by_status": contagens(list(painel.APPROVAL)),
        "runs": {
            "completed": sorte.randint(0, 900),
            "failed": sorte.randint(0, 50),
            "duration_p50_s": round(sorte.uniform(1, 30), 2),
            "duration_p95_s": round(sorte.uniform(30, 120), 2),
            "avg_tokens": round(sorte.uniform(100, 3000), 1),
        },
        "policy_denials": contagens(["fatura_de_outro_cliente", "codigo_sem_procedencia"]),
    }


Api = Callable[[str, datetime | None], dict[str, Any]]


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Callable[[Api], list[datetime | None]]:
    """Troca o cliente HTTP por uma função. Devolve a lista dos períodos pedidos."""

    def instalar(resposta: Api) -> list[datetime | None]:
        pedidos: list[datetime | None] = []

        def dashboard(token: str, since: datetime | None) -> dict[str, Any]:
            assert token == "token-de-teste"
            pedidos.append(since)
            return resposta(token, since)

        monkeypatch.setattr(client, "login", lambda email, password: "token-de-teste")
        monkeypatch.setattr(client, "dashboard", dashboard)
        return pedidos

    return instalar


def _entrar() -> AppTest:
    tela = AppTest.from_file(ARQUIVO, default_timeout=30)
    tela.run()
    tela.text_input[0].input("leitor@opspilot.example")
    tela.text_input[1].input("senha")
    tela.button[0].click()
    tela.run()
    return tela


def _metricas(tela: AppTest) -> dict[str, str]:
    return {metrica.label: metrica.value for metrica in tela.metric}


def _tabelas(tela: AppTest) -> list[dict[str, int]]:
    return [
        {linha["categoria"]: linha["quantidade"] for linha in tabela.value.to_dict("records")}
        for tabela in tela.dataframe
    ]


def test_sem_entrar_so_aparece_o_login() -> None:
    tela = AppTest.from_file(ARQUIVO, default_timeout=30)
    tela.run()
    assert not tela.exception
    assert len(tela.text_input) == 2
    assert not tela.metric


def test_senha_errada_mostra_mensagem_unica(monkeypatch: pytest.MonkeyPatch) -> None:
    def recusa(email: str, password: str) -> str:
        raise client.ApiError(401, "a API respondeu 401")

    monkeypatch.setattr(client, "login", recusa)
    tela = _entrar()
    assert [erro.value for erro in tela.error] == ["E-mail ou senha incorretos."]
    assert not tela.metric


@pytest.mark.parametrize("semente", [1, 2, 3])
def test_cada_numero_vem_da_api(api, semente: int) -> None:  # type: ignore[no-untyped-def]
    dados = _sorteio(semente)
    api(lambda token, since: dados)

    tela = _entrar()

    assert not tela.exception
    metricas = _metricas(tela)
    por_situacao = dados["requests_by_status"]
    assert metricas["Solicitações"] == str(sum(por_situacao.values()))
    assert metricas["Resolvidas sem pessoa"] == str(dados["resolved_without_human"])
    taxa = dados["resolved_without_human"] / dados["finished"]
    assert metricas["Das que tiveram desfecho"] == f"{taxa:.0%}"
    assert metricas["Falharam"] == str(por_situacao["failed"])
    execucoes = dados["runs"]
    assert metricas["Concluídas"] == str(execucoes["completed"])
    assert metricas["Com falha"] == str(execucoes["failed"])
    assert metricas["Tempo mediano"] == f"{execucoes['duration_p50_s']:.1f} s"
    assert metricas["Tempo p95"] == f"{execucoes['duration_p95_s']:.1f} s"

    traduzir = [painel.STATUS, painel.CHANNEL, painel.DEPARTMENT, painel.APPROVAL, {}]
    blocos = [
        "requests_by_status",
        "requests_by_channel",
        "escalated_by_department",
        "approvals_by_status",
        "policy_denials",
    ]
    esperado = [
        {nomes.get(chave, chave): valor for chave, valor in dados[bloco].items()}
        for bloco, nomes in zip(blocos, traduzir, strict=True)
    ]
    assert _tabelas(tela) == esperado
    assert "2026-11-11T12:00:00+00:00" in tela.caption[-1].value


def test_categoria_nova_da_api_aparece_sem_traducao(api) -> None:  # type: ignore[no-untyped-def]
    dados = _sorteio(4)
    dados["requests_by_status"]["situacao_nova"] = 7
    api(lambda token, since: dados)

    tela = _entrar()

    assert _tabelas(tela)[0]["situacao_nova"] == 7


def test_sem_desfecho_a_taxa_e_um_traco(api) -> None:  # type: ignore[no-untyped-def]
    dados = _sorteio(5)
    dados["finished"] = 0
    dados["runs"]["duration_p50_s"] = None
    api(lambda token, since: dados)

    metricas = _metricas(_entrar())

    assert metricas["Das que tiveram desfecho"] == "—"
    assert metricas["Tempo mediano"] == "—"


def test_periodo_escolhido_vira_since(api) -> None:  # type: ignore[no-untyped-def]
    pedidos = api(lambda token, since: _sorteio(6))
    tela = _entrar()
    # O padrão é o primeiro da lista: últimas 24 horas.
    assert pedidos[-1] is not None
    assert abs(datetime.now(UTC) - timedelta(days=1) - pedidos[-1]) < timedelta(minutes=1)

    tela.sidebar.selectbox[0].select("Tudo").run()
    assert pedidos[-1] is None


def test_sessao_vencida_volta_ao_login(monkeypatch: pytest.MonkeyPatch) -> None:
    def vencida(token: str, since: datetime | None) -> dict[str, Any]:
        raise client.ApiError(401, "a API respondeu 401")

    monkeypatch.setattr(client, "login", lambda email, password: "token-de-teste")
    monkeypatch.setattr(client, "dashboard", vencida)

    tela = _entrar()

    assert "token" not in tela.session_state
    assert [aviso.value for aviso in tela.warning] == ["Sua sessão expirou. Entre de novo."]
    assert len(tela.text_input) == 2


def test_api_fora_do_ar_mostra_o_erro_sem_numeros(monkeypatch: pytest.MonkeyPatch) -> None:
    def fora(token: str, since: datetime | None) -> dict[str, Any]:
        raise client.ApiError(0, "a API não respondeu")

    monkeypatch.setattr(client, "login", lambda email, password: "token-de-teste")
    monkeypatch.setattr(client, "dashboard", fora)

    tela = _entrar()

    assert [erro.value for erro in tela.error] == ["a API não respondeu"]
    assert not tela.metric
