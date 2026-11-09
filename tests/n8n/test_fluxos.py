"""Os cinco fluxos rodando de verdade: n8n -> API real -> banco de testes -> Mailpit.

Só roda por `python scripts/n8n.py --testes`, que sobe tudo e passa os endereços pelo ambiente.
O worker roda aqui mesmo, com o modelo falso: o que está em teste é a ligação entre o n8n e a API,
não a qualidade do modelo.
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, make_url, text

from app.agent.loop import AgentLimits
from app.agent.worker import process_next_run
from app.db.base import APP_ROLE
from app.domain.access import Actor
from app.domain.enums import ActorType
from app.llm.fake import FakeLLM
from app.llm.port import LLMRejected
from app.services import approvals
from tests.integration.conftest import APP_PASSWORD, APROVADOR

pytestmark = pytest.mark.n8n

WEBHOOK = "http://127.0.0.1:5678/webhook/opspilot"
MAILPIT = "http://127.0.0.1:8025"
# O agendamento roda a cada minuto; com folga para o n8n e a máquina lenta.
ESPERA = 150
CLASSIFICACAO = {"categoria": "suporte_tecnico", "urgencia_palpite": "media", "confianca": "media"}


def _pedir(metodo: str, url: str, corpo: dict[str, Any] | None = None) -> tuple[int, Any]:
    dados = json.dumps(corpo).encode() if corpo is not None else None
    pedido = urllib.request.Request(  # noqa: S310 - só localhost
        url, data=dados, method=metodo, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(pedido, timeout=60) as resposta:  # noqa: S310
            return resposta.status, json.loads(resposta.read() or b"null")
    except urllib.error.HTTPError as erro:
        return erro.code, json.loads(erro.read() or b"null")


@pytest.fixture(scope="module")
def admin_engine() -> Iterator[Engine]:
    if "OPSPILOT_E2E_API" not in os.environ:
        pytest.skip("rode por python scripts/n8n.py --testes")
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def app_engine(admin_engine: Engine) -> Iterator[Engine]:
    url = make_url(os.environ["TEST_DATABASE_URL"]).set(username=APP_ROLE, password=APP_PASSWORD)
    engine = create_engine(url)
    yield engine
    engine.dispose()


def _entrar(cliente: str, mensagem: str, id_: str | None = None) -> tuple[int, Any]:
    corpo = {"cliente": cliente, "mensagem": mensagem, "id": id_ or uuid.uuid4().hex}
    return _pedir("POST", f"{WEBHOOK}/entrada", corpo)


def _consultar(codigo: str, cliente: str) -> tuple[int, Any]:
    consulta = urllib.parse.urlencode({"codigo": codigo, "cliente": cliente})
    return _pedir("GET", f"{WEBHOOK}/situacao?{consulta}")


def _processar(app_engine: Engine, admin_engine: Engine, codigo: str, *roteiro: Any) -> None:
    """Roda o worker só nesta solicitação: as outras da fila não são deste teste."""
    with admin_engine.begin() as conexao:
        conexao.execute(
            text(
                "UPDATE agent_runs SET status = 'failed' WHERE status = 'queued' AND request_id "
                "<> (SELECT id FROM requests WHERE code = :c)"
            ),
            {"c": codigo},
        )
    resultado = process_next_run(
        app_engine, FakeLLM(roteiro), limits=AgentLimits(max_llm_attempts=1)
    )
    assert resultado is not None


def _emails(assunto: str) -> list[dict[str, Any]]:
    consulta = urllib.parse.urlencode({"query": f'subject:"{assunto}"'})
    _, resultado = _pedir("GET", f"{MAILPIT}/api/v1/search?{consulta}")
    # A busca do Mailpit é por palavra: o assunto exato é conferido aqui.
    return [m for m in resultado["messages"] if m["Subject"] == assunto]


def _esperar_email(assunto: str) -> dict[str, Any]:
    limite = time.monotonic() + ESPERA
    while time.monotonic() < limite:
        encontrados = _emails(assunto)
        if encontrados:
            _, completo = _pedir("GET", f"{MAILPIT}/api/v1/message/{encontrados[0]['ID']}")
            return completo  # type: ignore[no-any-return]
        time.sleep(5)
    pytest.fail(f"nenhum e-mail com o assunto {assunto!r} em {ESPERA} s")


def _email_do_cliente(admin_engine: Engine, cliente: str) -> str:
    with admin_engine.connect() as conexao:
        return conexao.execute(
            text("SELECT contact_email FROM customers WHERE code = :c"), {"c": cliente}
        ).scalar_one()


# Fluxo 1: entrada.


def test_entrada_cria_a_solicitacao_e_reenvio_nao_duplica(admin_engine: Engine) -> None:
    id_ = uuid.uuid4().hex
    status, corpo = _entrar("CLI-1001", "O portão da garagem não fecha.", id_)
    assert status == 202, corpo
    assert corpo["situacao"] == "received"
    status_de_novo, de_novo = _entrar("CLI-1001", "O portão da garagem não fecha.", id_)
    assert (status_de_novo, de_novo["solicitacao"]) == (200, corpo["solicitacao"])
    with admin_engine.connect() as conexao:
        canal = conexao.execute(
            text("SELECT channel FROM requests WHERE code = :c"), {"c": corpo["solicitacao"]}
        ).scalar_one()
    assert canal == "n8n"


def test_entrada_repassa_a_recusa_da_api(admin_engine: Engine) -> None:
    status, corpo = _entrar("CLI-999999", "Olá")
    assert (status, corpo["erro"]) == (422, "cliente não encontrado")
    status, _ = _pedir("POST", f"{WEBHOOK}/entrada", {"cliente": "CLI-1001", "mensagem": "Olá"})
    assert status == 422


# Fluxo 2: consulta.


def test_consulta_so_responde_ao_cliente_dono(admin_engine: Engine) -> None:
    codigo = _entrar("CLI-1001", "Preciso da segunda via.")[1]["solicitacao"]

    status, corpo = _consultar(codigo, "CLI-1001")
    assert status == 200
    assert corpo == {"solicitacao": codigo, "situacao": "received", "resposta": None}

    assert _consultar(codigo, "CLI-1002")[0] == 404
    assert _consultar("SOL-1;DROP", "CLI-1001")[0] == 404
    assert _consultar("SOL-999999999", "CLI-1001")[0] == 404


# Fluxos 3, 4 e 5: avisos.


def test_cliente_recebe_o_desfecho_uma_vez_so(app_engine: Engine, admin_engine: Engine) -> None:
    codigo = _entrar("CLI-1001", "O interfone do bloco B está mudo.")[1]["solicitacao"]
    pergunta = "Pode dizer se o problema é só no seu apartamento?"
    _processar(
        app_engine,
        admin_engine,
        codigo,
        CLASSIFICACAO,
        {"acao": "finalizar", "desfecho": "aguardando_informacao", "mensagem": pergunta},
    )

    email = _esperar_email(f"Sua solicitação {codigo}")

    assert [destino["Address"] for destino in email["To"]] == [
        _email_do_cliente(admin_engine, "CLI-1001")
    ]
    assert pergunta in email["Text"]
    assert "aguardando uma informação sua" in email["Text"]
    assert _consultar(codigo, "CLI-1001")[1]["resposta"] == pergunta
    # O cursor andou: a execução seguinte do agendamento não manda de novo.
    time.sleep(75)
    assert len(_emails(f"Sua solicitação {codigo}")) == 1


def test_cenario_c_pelo_n8n(app_engine: Engine, admin_engine: Engine) -> None:
    codigo = _entrar("CLI-1002", "Quero a baixa da FAT-5120, paguei em dinheiro.")[1]["solicitacao"]
    _processar(
        app_engine,
        admin_engine,
        codigo,
        {"categoria": "financeiro", "urgencia_palpite": "media", "confianca": "media"},
        {
            "acao": "solicitar_aprovacao_humana",
            "operacao": "baixa_manual",
            "fatura": "FAT-5120",
            "motivo": "Cliente diz que pagou em dinheiro",
        },
    )

    financeiro = _esperar_email(f"Aprovação pendente: {codigo}")
    assert [destino["Address"] for destino in financeiro["To"]] == ["financeiro@opspilot.example"]
    pendente = _esperar_email(f"Sua solicitação {codigo}")
    assert "depende da análise de uma pessoa" in pendente["Text"]

    with admin_engine.connect() as conexao:
        aprovacao = conexao.execute(
            text(
                "SELECT a.code FROM approvals a JOIN requests r ON r.id = a.request_id "
                "WHERE r.code = :c"
            ),
            {"c": codigo},
        ).scalar_one()
    decisao = approvals.decide(
        app_engine,
        actor=Actor(ActorType.USER, APROVADOR.code),
        code=aprovacao,
        approve=True,
        note=None,
    )
    assert decisao.problem is None

    # Agora a solicitação está resolvida, e o texto vem do backend, não do agente.
    limite = time.monotonic() + ESPERA
    while time.monotonic() < limite:
        textos = [
            _pedir("GET", f"{MAILPIT}/api/v1/message/{m['ID']}")[1]["Text"]
            for m in _emails(f"Sua solicitação {codigo}")
        ]
        if any("A baixa manual da fatura FAT-5120 foi registrada." in t for t in textos):
            break
        time.sleep(5)
    else:
        pytest.fail("o cliente não recebeu o aviso da baixa")


def test_equipe_recebe_o_alerta_de_falha(app_engine: Engine, admin_engine: Engine) -> None:
    codigo = _entrar("CLI-1001", "Preciso de ajuda.")[1]["solicitacao"]
    _processar(app_engine, admin_engine, codigo, LLMRejected("modelo recusou"))

    alerta = _esperar_email(f"Falha no atendimento: {codigo}")

    assert [destino["Address"] for destino in alerta["To"]] == ["suporte@opspilot.example"]
    # O cliente não recebe nada: falha não é desfecho.
    assert _emails(f"Sua solicitação {codigo}") == []
