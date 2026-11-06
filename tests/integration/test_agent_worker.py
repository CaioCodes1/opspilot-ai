"""A fila no Postgres: quem pega o quê, e o que acontece quando um worker morre."""

import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError

from app.agent.loop import AgentLimits
from app.agent.worker import MAX_RUN_ATTEMPTS, claim_next_run, process_next_run, run_forever
from app.domain.enums import RunOutcome, RunStatus
from app.llm.fake import FakeLLM
from app.llm.port import LLMUnavailable

pytestmark = pytest.mark.integration

UMA_TENTATIVA = AgentLimits(max_llm_attempts=1)
RESPOSTAS = (
    {"categoria": "outros", "urgencia_palpite": "media", "confianca": "media"},
    {"acao": "finalizar", "desfecho": "aguardando_informacao", "mensagem": "Qual é o problema?"},
)


@dataclass(frozen=True)
class Enfileirada:
    request_id: uuid.UUID
    run_id: uuid.UUID


@pytest.fixture(autouse=True)
def fila_vazia(admin_engine: Engine) -> Iterator[None]:
    """Outros testes deixam execuções para trás, e nada aqui pode ser apagado."""

    def limpar() -> None:
        with admin_engine.begin() as conexao:
            conexao.execute(
                text(
                    "UPDATE agent_runs SET status = 'failed', locked_until = NULL "
                    "WHERE status = 'queued' OR (status = 'running' AND locked_until IS NOT NULL)"
                )
            )

    limpar()
    yield
    limpar()


def _enfileirar(engine: Engine, mensagem: str = "Preciso de ajuda.", **campos: Any) -> Enfileirada:
    with engine.begin() as conexao:
        solicitacao = conexao.execute(
            text(
                "INSERT INTO requests "
                "(customer_id, channel, message, idempotency_key, payload_hash) "
                "SELECT id, 'api', :m, :k, 'hash' FROM customers WHERE number = 1001 "
                "RETURNING id"
            ),
            {"m": mensagem, "k": uuid.uuid4().hex},
        ).scalar_one()
        execucao = conexao.execute(
            text("INSERT INTO agent_runs (request_id) VALUES (:r) RETURNING id"),
            {"r": solicitacao},
        ).scalar_one()
        for coluna, expressao in campos.items():
            conexao.execute(
                text(f"UPDATE agent_runs SET {coluna} = {expressao} WHERE id = :r"),  # noqa: S608
                {"r": execucao},
            )
    return Enfileirada(solicitacao, execucao)


def _linha(engine: Engine, item: Enfileirada) -> Any:
    with engine.connect() as conexao:
        return conexao.execute(
            text(
                "SELECT r.status, r.attempts, r.locked_until, r.started_at, r.error_code, "
                "s.status AS solicitacao FROM agent_runs r "
                "JOIN requests s ON s.id = r.request_id WHERE r.id = :r"
            ),
            {"r": item.run_id},
        ).one()


def test_fila_vazia_nao_devolve_nada(app_engine: Engine) -> None:
    assert claim_next_run(app_engine) is None


def test_reivindicar_marca_a_execucao_e_monta_o_contexto_pelo_banco(
    app_engine: Engine, admin_engine: Engine
) -> None:
    item = _enfileirar(admin_engine, "Mensagem gravada")

    contexto = claim_next_run(app_engine)

    assert contexto is not None
    assert contexto.run_id == item.run_id
    assert contexto.request_id == item.request_id
    assert contexto.message == "Mensagem gravada"
    linha = _linha(admin_engine, item)
    assert (linha.status, linha.attempts, linha.solicitacao) == ("running", 1, "processing")
    assert linha.locked_until is not None
    assert linha.started_at is not None


def test_a_mesma_execucao_nao_e_pega_duas_vezes(app_engine: Engine, admin_engine: Engine) -> None:
    _enfileirar(admin_engine)

    assert claim_next_run(app_engine) is not None
    assert claim_next_run(app_engine) is None


def test_execucao_agendada_para_depois_espera(app_engine: Engine, admin_engine: Engine) -> None:
    _enfileirar(admin_engine, available_at="now() + interval '1 hour'")

    assert claim_next_run(app_engine) is None


def test_mais_antiga_primeiro(app_engine: Engine, admin_engine: Engine) -> None:
    nova = _enfileirar(admin_engine, available_at="now() - interval '1 minute'")
    antiga = _enfileirar(admin_engine, available_at="now() - interval '1 hour'")

    primeira = claim_next_run(app_engine)
    segunda = claim_next_run(app_engine)

    assert primeira is not None
    assert segunda is not None
    assert (primeira.run_id, segunda.run_id) == (antiga.run_id, nova.run_id)


def test_workers_simultaneos_nunca_pegam_a_mesma(app_engine: Engine, admin_engine: Engine) -> None:
    itens = {_enfileirar(admin_engine).run_id for _ in range(12)}
    pegas: list[uuid.UUID] = []
    trava = threading.Lock()
    largada = threading.Barrier(4)

    def worker() -> None:
        largada.wait()
        while (contexto := claim_next_run(app_engine)) is not None:
            with trava:
                pegas.append(contexto.run_id)

    fios = [threading.Thread(target=worker) for _ in range(4)]
    for fio in fios:
        fio.start()
    for fio in fios:
        fio.join()

    assert len(pegas) == len(itens)
    assert set(pegas) == itens


def test_trava_de_outro_worker_nao_faz_esperar(app_engine: Engine, admin_engine: Engine) -> None:
    travada = _enfileirar(admin_engine, available_at="now() - interval '1 hour'")
    livre = _enfileirar(admin_engine)
    with app_engine.begin() as conexao:
        conexao.execute(
            text("SELECT id FROM agent_runs WHERE id = :r FOR UPDATE"), {"r": travada.run_id}
        )

        contexto = claim_next_run(app_engine)

    assert contexto is not None
    assert contexto.run_id == livre.run_id


def test_execucao_de_worker_morto_volta_quando_o_prazo_vence(
    app_engine: Engine, admin_engine: Engine
) -> None:
    item = _enfileirar(admin_engine)
    assert claim_next_run(app_engine, lease=timedelta(seconds=-1)) is not None

    contexto = claim_next_run(app_engine)

    assert contexto is not None
    assert contexto.run_id == item.run_id
    assert _linha(admin_engine, item).attempts == 2


def test_execucao_dentro_do_prazo_nao_e_tomada(app_engine: Engine, admin_engine: Engine) -> None:
    _enfileirar(admin_engine)
    assert claim_next_run(app_engine, lease=timedelta(minutes=5)) is not None

    assert claim_next_run(app_engine) is None


def test_execucao_que_sempre_derruba_o_worker_para_de_ser_tentada(
    app_engine: Engine, admin_engine: Engine
) -> None:
    item = _enfileirar(admin_engine)
    for _ in range(MAX_RUN_ATTEMPTS):
        assert claim_next_run(app_engine, lease=timedelta(seconds=-1)) is not None

    assert claim_next_run(app_engine) is None

    linha = _linha(admin_engine, item)
    assert (linha.status, linha.solicitacao) == ("failed", "failed")
    assert linha.error_code == "worker_interrompido"
    assert linha.attempts == MAX_RUN_ATTEMPTS


def test_retomar_nao_desfaz_um_encaminhamento(app_engine: Engine, admin_engine: Engine) -> None:
    item = _enfileirar(admin_engine)
    with admin_engine.begin() as conexao:
        conexao.execute(
            text("UPDATE requests SET status = 'escalated' WHERE id = :r"), {"r": item.request_id}
        )

    assert claim_next_run(app_engine) is not None

    assert _linha(admin_engine, item).solicitacao == "escalated"


def test_processa_ate_o_estado_final(app_engine: Engine, admin_engine: Engine) -> None:
    item = _enfileirar(admin_engine)

    resultado = process_next_run(app_engine, FakeLLM(RESPOSTAS), limits=UMA_TENTATIVA)

    assert resultado is not None
    assert resultado.outcome is RunOutcome.AWAITING_INFO
    linha = _linha(admin_engine, item)
    assert (linha.status, linha.solicitacao) == ("completed", "awaiting_info")
    assert linha.locked_until is None


def test_retomada_continua_a_sequencia_dos_passos(app_engine: Engine, admin_engine: Engine) -> None:
    # `agent_steps` só cresce: a segunda tentativa não pode reusar a numeração da primeira.
    item = _enfileirar(admin_engine)
    with admin_engine.begin() as conexao:
        conexao.execute(
            text(
                "INSERT INTO agent_steps (run_id, sequence, kind, status) "
                "VALUES (:r, 1, 'classification', 'ok')"
            ),
            {"r": item.run_id},
        )

    process_next_run(app_engine, FakeLLM(RESPOSTAS), limits=UMA_TENTATIVA)

    with admin_engine.connect() as conexao:
        sequencias = conexao.execute(
            text("SELECT sequence FROM agent_steps WHERE run_id = :r ORDER BY sequence"),
            {"r": item.run_id},
        ).scalars()
        assert list(sequencias) == [1, 2, 3]


def test_fila_vazia_nao_chama_o_modelo(app_engine: Engine) -> None:
    fake = FakeLLM([])

    assert process_next_run(app_engine, fake) is None
    assert fake.calls == []


def test_defeito_numa_execucao_nao_derruba_o_worker(
    app_engine: Engine, admin_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    item = _enfileirar(admin_engine, "Meu telefone secreto é 99999")

    class Quebrado(FakeLLM):
        def complete(self, *_: Any, **__: Any) -> Any:
            raise RuntimeError("Meu telefone secreto é 99999")

    resultado = process_next_run(app_engine, Quebrado())

    assert resultado is not None
    assert resultado.status is RunStatus.FAILED
    linha = _linha(admin_engine, item)
    assert (linha.status, linha.solicitacao) == ("failed", "failed")
    assert linha.error_code == "erro_interno"
    # A mensagem da exceção pode repetir o texto do cliente: no log, só o tipo.
    assert "RuntimeError" in caplog.text
    assert "99999" not in caplog.text


def test_outro_worker_assumiu_e_este_nao_sobrescreve(
    app_engine: Engine, admin_engine: Engine
) -> None:
    item = _enfileirar(admin_engine)

    class PerdeOPrazo(FakeLLM):
        def complete(self, *argumentos: Any, **opcoes: Any) -> Any:
            with admin_engine.begin() as conexao:
                conexao.execute(
                    text("UPDATE agent_runs SET status = 'queued' WHERE id = :r"),
                    {"r": item.run_id},
                )
            return super().complete(*argumentos, **opcoes)

    resultado = process_next_run(app_engine, PerdeOPrazo(RESPOSTAS), limits=UMA_TENTATIVA)

    assert resultado is not None
    assert resultado.status is RunStatus.RUNNING
    assert _linha(admin_engine, item).status == "queued"


def test_banco_fora_ao_registrar_a_falha_nao_derruba_o_worker(
    app_engine: Engine, admin_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enfileirar(admin_engine)

    def fora(*_: Any, **__: Any) -> None:
        raise OperationalError("SELECT 1", {}, Exception("fora"))

    monkeypatch.setattr("app.agent.worker.run_agent", fora)
    monkeypatch.setattr("app.agent.worker.fail_run", fora)

    resultado = process_next_run(app_engine, FakeLLM())

    assert resultado is not None
    assert resultado.status is RunStatus.FAILED


def test_o_worker_aquece_processa_e_para(app_engine: Engine, admin_engine: Engine) -> None:
    item = _enfileirar(admin_engine)
    fake = FakeLLM(RESPOSTAS)
    pausas: list[float] = []
    voltas = iter([False, False, True])

    run_forever(app_engine, fake, should_stop=lambda: next(voltas), sleep=pausas.append)

    assert _linha(admin_engine, item).status == "completed"
    assert pausas == [2.0]


def test_o_worker_sobe_mesmo_com_o_modelo_fora(
    app_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeLLM(warm_up_error=LLMUnavailable("x"))
    voltas = iter([False, True])

    run_forever(app_engine, fake, should_stop=lambda: next(voltas), sleep=lambda _: None)

    assert "llm_unavailable" in caplog.text


def test_o_worker_sobrevive_ao_banco_fora(
    app_engine: Engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fora(*_: Any, **__: Any) -> None:
        raise OperationalError("SELECT 1", {}, Exception("fora"))

    monkeypatch.setattr("app.agent.worker.process_next_run", fora)
    pausas: list[float] = []
    voltas = iter([False, True])

    run_forever(app_engine, FakeLLM(), should_stop=lambda: next(voltas), sleep=pausas.append)

    assert pausas == [2.0]
    assert "banco indisponível" in caplog.text
