"""O contrato da porta do LLM: o mesmo conjunto de testes para todo provedor.

Cada provedor entra como um `Montagem`, que sabe produzir cada situação do jeito dele. O teste não
sabe qual está usando, e é isso que garante que trocar o provedor não muda o comportamento.

- `fake`: roteiro e falhas simuladas. Roda sempre.
- `ollama_protocolo`: respostas no formato do Ollama e falhas em socket de verdade, sem o Ollama.
  Roda sempre. Prova a tradução do adaptador, não o modelo.
- `ollama_real`: o modelo de verdade e falhas provocadas de verdade. Só com `pytest -m ollama`.

Em `ollama_real`, a resposta inválida vem do próprio modelo (cortado no primeiro token), o tempo
esgotado de um prazo curto demais e a indisponibilidade de uma porta fechada.
"""

import json
import socket
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, fields

import httpx2
import pytest

from app.core.config import LLMSettings
from app.domain.knowledge import EMBEDDING_DIMENSIONS
from app.llm.fake import FakeLLM
from app.llm.ollama import OllamaProvider
from app.llm.port import (
    LLMError,
    LLMInvalidResponse,
    LLMProvider,
    LLMRejected,
    LLMRequestTooLarge,
    LLMTimeout,
    LLMUnavailable,
    Message,
    StructuredReply,
)

SEGREDO_DA_MENSAGEM = "TEXTO-DO-CLIENTE-NAO-PODE-VAZAR"
MENSAGENS = (
    Message("system", "Classifique a mensagem."),
    Message("user", f"O elevador quebrou. {SEGREDO_DA_MENSAGEM}"),
)
# Só uma categoria é permitida, e não é a óbvia. Se o modelo a devolve, a gramática foi aplicada.
ESQUEMA = {
    "type": "object",
    "properties": {"categoria": {"type": "string", "enum": ["cadastro"]}},
    "required": ["categoria"],
    "additionalProperties": False,
}
TOKENS = 32
GRANDE_DEMAIS = (Message("user", "x" * 9000),)
BYTES_INVALIDOS = (Message("user", "\ud800"),)


@dataclass(frozen=True)
class Montagem:
    responde: Callable[[], LLMProvider]
    invalido: Callable[[], LLMProvider]
    fora_do_ar: Callable[[], LLMProvider]
    demora: Callable[[], LLMProvider]
    # Em `ollama_real`, um teto de 1 token é o que faz o próprio modelo devolver JSON incompleto.
    tokens_para_invalido: int = TOKENS


def _porta_fechada() -> str:
    with socket.socket() as ouvinte:
        ouvinte.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{ouvinte.getsockname()[1]}"


@pytest.fixture
def servidor_mudo() -> Iterator[str]:
    """Aceita a conexão e nunca responde: é assim que um processo travado se parece."""
    with socket.socket() as ouvinte:
        ouvinte.bind(("127.0.0.1", 0))
        ouvinte.listen()
        encerrar = threading.Event()
        conexoes: list[socket.socket] = []
        ouvinte.settimeout(0.05)

        def aceitar() -> None:
            while not encerrar.is_set():
                try:
                    conexoes.append(ouvinte.accept()[0])
                except TimeoutError:
                    continue

        fio = threading.Thread(target=aceitar, daemon=True)
        fio.start()
        yield f"http://127.0.0.1:{ouvinte.getsockname()[1]}"
        encerrar.set()
        fio.join()
        for conexao in conexoes:
            conexao.close()


def _resposta_do_ollama(pedido: httpx2.Request) -> httpx2.Response:
    """O formato registrado de `POST /api/chat`. Quando há mensagens, devolve o primeiro valor da
    gramática recebida: se o adaptador não enviasse `format`, esta função quebraria o teste."""
    corpo = json.loads(pedido.content)
    if pedido.url.path == "/api/embed":
        return httpx2.Response(
            200,
            json={
                "model": corpo["model"],
                "embeddings": [[0.1] * EMBEDDING_DIMENSIONS for _ in corpo["input"]],
            },
        )
    if not corpo["messages"]:
        return httpx2.Response(200, json={"model": corpo["model"], "done_reason": "load"})
    valor = corpo["format"]["properties"]["categoria"]["enum"][0]
    return httpx2.Response(
        200,
        json={
            "model": corpo["model"],
            "message": {"role": "assistant", "content": json.dumps({"categoria": valor})},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 40,
            "eval_count": 7,
            "total_duration": 1,
        },
    )


def _ollama_protocolo(
    *, base_url: str = "http://ollama.invalid", timeout_s: float = 180.0, responder=None
) -> OllamaProvider:
    transporte = httpx2.MockTransport(responder) if responder else None
    return OllamaProvider(
        base_url=base_url, model="modelo", request_timeout_s=timeout_s, transport=transporte
    )


def _montagem_fake() -> Montagem:
    return Montagem(
        responde=lambda: FakeLLM([{"categoria": "cadastro"}]),
        invalido=lambda: FakeLLM(["isto não é JSON"]),
        fora_do_ar=lambda: FakeLLM(
            [LLMUnavailable("fora do ar")],
            warm_up_error=LLMUnavailable("fora do ar"),
            embedding_errors=[LLMUnavailable("fora do ar")],
        ),
        demora=lambda: FakeLLM([LLMTimeout("prazo")]),
    )


def _montagem_protocolo(servidor_mudo: str) -> Montagem:
    return Montagem(
        responde=lambda: _ollama_protocolo(responder=_resposta_do_ollama),
        invalido=lambda: _ollama_protocolo(
            responder=lambda _: httpx2.Response(200, json={"message": {"content": "não é JSON"}})
        ),
        fora_do_ar=lambda: _ollama_protocolo(base_url=_porta_fechada()),
        demora=lambda: _ollama_protocolo(base_url=servidor_mudo, timeout_s=0.2),
    )


def _montagem_real() -> Montagem:
    settings = LLMSettings()
    real = OllamaProvider.from_settings(settings)
    try:
        real.warm_up()
    except LLMError as erro:
        # Falha, não pula: quem pediu `-m ollama` não pode receber verde sem o modelo ter rodado.
        pytest.fail(f"o Ollama precisa estar ligado para `-m ollama`: {erro.code}")
    return Montagem(
        responde=lambda: real,
        invalido=lambda: real,
        fora_do_ar=lambda: OllamaProvider(base_url=_porta_fechada(), model=settings.ollama_model),
        demora=lambda: OllamaProvider(
            base_url=settings.ollama_url, model=settings.ollama_model, request_timeout_s=0.001
        ),
        tokens_para_invalido=1,
    )


@pytest.fixture(
    params=[
        "fake",
        "ollama_protocolo",
        pytest.param("ollama_real", marks=pytest.mark.ollama),
    ]
)
def montagem(request: pytest.FixtureRequest, servidor_mudo: str) -> Montagem:
    if request.param == "fake":
        return _montagem_fake()
    if request.param == "ollama_protocolo":
        return _montagem_protocolo(servidor_mudo)
    return _montagem_real()


def test_devolve_o_objeto_pedido_pela_gramatica(montagem: Montagem) -> None:
    resposta = montagem.responde().complete(MENSAGENS, ESQUEMA, max_output_tokens=TOKENS)

    assert isinstance(resposta, StructuredReply)
    assert resposta.data == {"categoria": "cadastro"}


def test_devolve_tokens_e_duracao(montagem: Montagem) -> None:
    resposta = montagem.responde().complete(MENSAGENS, ESQUEMA, max_output_tokens=TOKENS)

    assert resposta.input_tokens > 0
    assert resposta.output_tokens > 0
    assert resposta.duration_ms >= 0
    assert resposta.model


def test_a_resposta_nao_expoe_detalhe_do_provedor(montagem: Montagem) -> None:
    resposta = montagem.responde().complete(MENSAGENS, ESQUEMA, max_output_tokens=TOKENS)

    assert {campo.name for campo in fields(resposta)} == {
        "data",
        "model",
        "input_tokens",
        "output_tokens",
        "duration_ms",
    }


def test_resposta_invalida_vira_erro(montagem: Montagem) -> None:
    with pytest.raises(LLMInvalidResponse) as falha:
        montagem.invalido().complete(
            MENSAGENS, ESQUEMA, max_output_tokens=montagem.tokens_para_invalido
        )

    assert falha.value.code == "llm_invalid_response"
    assert falha.value.retryable is True


def test_fora_do_ar_vira_erro(montagem: Montagem) -> None:
    with pytest.raises(LLMUnavailable) as falha:
        montagem.fora_do_ar().complete(MENSAGENS, ESQUEMA, max_output_tokens=TOKENS)

    assert falha.value.code == "llm_unavailable"
    assert falha.value.retryable is True


def test_tempo_esgotado_vira_erro(montagem: Montagem) -> None:
    with pytest.raises(LLMTimeout) as falha:
        montagem.demora().complete(MENSAGENS, ESQUEMA, max_output_tokens=TOKENS)

    assert falha.value.code == "llm_timeout"
    assert falha.value.retryable is True


def test_pedido_que_nao_cabe_e_recusado_antes_de_sair(montagem: Montagem) -> None:
    # A montagem fora do ar prova que nada saiu: se tentasse conectar, o erro seria outro.
    with pytest.raises(LLMRequestTooLarge) as falha:
        montagem.fora_do_ar().complete(GRANDE_DEMAIS, ESQUEMA, max_output_tokens=TOKENS)

    assert falha.value.retryable is False


def test_texto_que_nao_e_unicode_valido_e_recusado(montagem: Montagem) -> None:
    with pytest.raises(LLMRejected) as falha:
        montagem.fora_do_ar().complete(BYTES_INVALIDOS, ESQUEMA, max_output_tokens=TOKENS)

    assert falha.value.retryable is False


@pytest.mark.parametrize("situacao", ["invalido", "fora_do_ar", "demora"])
def test_o_erro_nao_carrega_o_texto_da_mensagem(montagem: Montagem, situacao: str) -> None:
    provedor = getattr(montagem, situacao)()
    tokens = montagem.tokens_para_invalido if situacao == "invalido" else TOKENS

    with pytest.raises(LLMError) as falha:
        provedor.complete(MENSAGENS, ESQUEMA, max_output_tokens=tokens)

    assert SEGREDO_DA_MENSAGEM not in str(falha.value)
    assert falha.value.__cause__ is None


def test_aquecer_deixa_o_modelo_responder(montagem: Montagem) -> None:
    provedor = montagem.responde()

    provedor.warm_up()

    assert provedor.complete(MENSAGENS, ESQUEMA, max_output_tokens=TOKENS).data


def test_embeddings_devolvem_um_vetor_por_texto_e_dizem_de_qual_modelo(
    montagem: Montagem,
) -> None:
    resposta = montagem.responde().embed(["O portão travou.", "Qual a multa?"])

    assert [len(vetor) for vetor in resposta.vectors] == [EMBEDDING_DIMENSIONS] * 2
    assert resposta.model
    assert all(isinstance(valor, float) for valor in resposta.vectors[0])


def test_embeddings_com_o_provedor_fora_do_ar_avisam(montagem: Montagem) -> None:
    with pytest.raises(LLMUnavailable):
        montagem.fora_do_ar().embed(["texto"])


def test_embeddings_recusam_o_que_nao_cabe_antes_de_chamar(montagem: Montagem) -> None:
    with pytest.raises(LLMRequestTooLarge):
        montagem.responde().embed(["x" * 9000])


def test_embeddings_recusam_texto_vazio_e_bytes_invalidos(montagem: Montagem) -> None:
    for textos in ([], [""], ["\ud800"]):
        with pytest.raises(LLMRejected):
            montagem.responde().embed(textos)


def test_aquecer_com_o_provedor_fora_do_ar_avisa(montagem: Montagem) -> None:
    with pytest.raises(LLMUnavailable):
        montagem.fora_do_ar().warm_up()
