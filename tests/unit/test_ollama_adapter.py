"""O que é só do Ollama: o pedido que sai e cada resposta estranha que pode voltar."""

import json
from typing import Any

import httpx2
import pytest

from app.core.config import LLMSettings
from app.llm.ollama import OllamaProvider
from app.llm.port import (
    LLMInvalidResponse,
    LLMRejected,
    LLMTimeout,
    LLMUnavailable,
    Message,
)

MENSAGENS = [Message("system", "regras"), Message("user", "texto")]
ESQUEMA: dict[str, Any] = {"type": "object", "properties": {"a": {"type": "string"}}}
OK: dict[str, Any] = {
    "message": {"role": "assistant", "content": '{"a": "b"}'},
    "done": True,
    "done_reason": "stop",
    "prompt_eval_count": 40,
    "eval_count": 7,
}


def _provedor(resposta: httpx2.Response | Exception, pedidos: list[Any] | None = None):
    def responder(pedido: httpx2.Request) -> httpx2.Response:
        if pedidos is not None:
            pedidos.append(pedido)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta

    return OllamaProvider(
        base_url="http://ollama.invalid",
        model="qwen",
        keep_alive="2h",
        context_tokens=4096,
        transport=httpx2.MockTransport(responder),
    )


def _completar(provedor: OllamaProvider):
    return provedor.complete(MENSAGENS, ESQUEMA, max_output_tokens=64)


def test_o_pedido_leva_gramatica_contexto_teto_e_keep_alive() -> None:
    pedidos: list[httpx2.Request] = []

    _completar(_provedor(httpx2.Response(200, json=OK), pedidos))

    assert pedidos[0].url.path == "/api/chat"
    assert json.loads(pedidos[0].content) == {
        "model": "qwen",
        "stream": False,
        "keep_alive": "2h",
        "format": ESQUEMA,
        "messages": [
            {"role": "system", "content": "regras"},
            {"role": "user", "content": "texto"},
        ],
        "options": {"temperature": 0, "seed": 42, "num_ctx": 4096, "num_predict": 64},
    }


def test_o_aquecimento_carrega_com_o_mesmo_contexto_das_chamadas() -> None:
    # Com outro `num_ctx`, a primeira chamada recarregaria o modelo do disco.
    pedidos: list[httpx2.Request] = []
    resposta = httpx2.Response(200, json={"done": True, "done_reason": "load"})

    _provedor(resposta, pedidos).warm_up()

    assert json.loads(pedidos[0].content) == {
        "model": "qwen",
        "stream": False,
        "keep_alive": "2h",
        "messages": [],
        "options": {"num_ctx": 4096},
    }


def test_o_aquecimento_tem_prazo_maior_que_as_chamadas() -> None:
    pedidos: list[httpx2.Request] = []
    provedor = OllamaProvider(
        base_url="http://ollama.invalid",
        model="qwen",
        connect_timeout_s=2.0,
        request_timeout_s=10.0,
        warm_up_timeout_s=300.0,
        transport=httpx2.MockTransport(
            lambda pedido: pedidos.append(pedido) or httpx2.Response(200, json=OK)
        ),
    )

    provedor.warm_up()
    _completar(provedor)

    aquecer, chamar = (pedido.extensions["timeout"] for pedido in pedidos)
    assert aquecer["read"] == 300.0
    assert chamar["read"] == 10.0
    assert aquecer["connect"] == chamar["connect"] == 2.0


def test_tokens_vem_dos_contadores_do_ollama() -> None:
    resposta = _completar(_provedor(httpx2.Response(200, json=OK)))

    assert (resposta.input_tokens, resposta.output_tokens) == (40, 7)
    assert resposta.model == "qwen"


@pytest.mark.parametrize("contador", [None, "40", -1, True, 1.5])
def test_contador_estranho_nao_vira_numero(contador: Any) -> None:
    corpo = {**OK, "prompt_eval_count": contador}

    assert _completar(_provedor(httpx2.Response(200, json=corpo))).input_tokens == 0


def test_contador_ausente_nao_derruba_uma_resposta_boa() -> None:
    corpo = {k: v for k, v in OK.items() if k not in ("prompt_eval_count", "eval_count")}

    assert _completar(_provedor(httpx2.Response(200, json=corpo))).data == {"a": "b"}


@pytest.mark.parametrize(
    "excecao",
    [
        httpx2.ReadTimeout("x"),
        httpx2.WriteTimeout("x"),
        httpx2.PoolTimeout("x"),
    ],
)
def test_todo_tipo_de_prazo_vira_o_mesmo_erro(excecao: Exception) -> None:
    with pytest.raises(LLMTimeout):
        _completar(_provedor(excecao))


@pytest.mark.parametrize(
    "excecao",
    [
        httpx2.ConnectError("x"),
        # O Windows demora a recusar uma porta fechada: isso é fora do ar, não modelo lento.
        httpx2.ConnectTimeout("x"),
        httpx2.ReadError("x"),
        httpx2.RemoteProtocolError("x"),
        httpx2.ProxyError("x"),
    ],
)
def test_toda_falha_de_rede_vira_o_mesmo_erro(excecao: Exception) -> None:
    with pytest.raises(LLMUnavailable):
        _completar(_provedor(excecao))


def test_url_que_o_cliente_recusa_vira_erro_da_porta() -> None:
    with pytest.raises(LLMRejected):
        OllamaProvider(base_url="http://127.0.0.1:porta", model="qwen")


@pytest.mark.parametrize("url", ["http://[nao-e-host", "nao-e-url", "http://exa mple"])
def test_url_que_so_falha_ao_conectar_vira_erro_da_porta(url: str) -> None:
    with pytest.raises(LLMUnavailable):
        _completar(OllamaProvider(base_url=url, model="qwen"))


@pytest.mark.parametrize("codigo", [429, 500, 502, 503])
def test_erro_passageiro_do_servidor_pode_ser_repetido(codigo: int) -> None:
    corpo = {"error": "failed to allocate CUDA_Host buffer em C:\\Users\\fulano"}

    with pytest.raises(LLMUnavailable) as falha:
        _completar(_provedor(httpx2.Response(codigo, json=corpo)))

    # O texto do Ollama traz caminhos da máquina: fica só o código.
    assert "fulano" not in str(falha.value)


@pytest.mark.parametrize("codigo", [400, 404])
def test_pedido_recusado_nao_pode_ser_repetido(codigo: int) -> None:
    corpo = {"error": 'model "qwen" not found'}

    with pytest.raises(LLMRejected) as falha:
        _completar(_provedor(httpx2.Response(codigo, json=corpo)))

    assert falha.value.retryable is False


def test_redirecionamento_nao_e_seguido() -> None:
    resposta = httpx2.Response(307, headers={"location": "http://outro.invalid/roubar"})

    with pytest.raises(LLMRejected):
        _completar(_provedor(resposta))


@pytest.mark.parametrize(
    "corpo",
    [
        # Corpo que não é JSON, ou JSON que não é a resposta do Ollama.
        "<html>proxy</html>",
        "[1, 2]",
        "null",
        "{}",
        '{"error": "falhou no meio"}',
        '{"message": null}',
        '{"message": {"content": null}}',
        '{"message": {"content": 5}}',
        '{"message": "texto"}',
        # O conteúdo da mensagem não é um objeto JSON.
        '{"message": {"content": ""}}',
        '{"message": {"content": "desculpe, não posso"}}',
        '{"message": {"content": "[1]"}}',
        '{"message": {"content": "{\\"a\\": "}}',
    ],
)
def test_resposta_estranha_nunca_vira_resultado(corpo: str) -> None:
    with pytest.raises(LLMInvalidResponse):
        _completar(_provedor(httpx2.Response(200, text=corpo)))


def test_json_com_aninhamento_absurdo_nao_derruba_com_outro_erro() -> None:
    conteudo = "[" * 200_000
    corpo = {"message": {"content": conteudo}}

    with pytest.raises(LLMInvalidResponse):
        _completar(_provedor(httpx2.Response(200, json=corpo)))


def test_resposta_cortada_pelo_teto_nao_vale_mesmo_com_json_completo() -> None:
    corpo = {**OK, "done_reason": "length"}

    with pytest.raises(LLMInvalidResponse):
        _completar(_provedor(httpx2.Response(200, json=corpo)))


def test_o_erro_nao_guarda_a_resposta_do_modelo() -> None:
    corpo = {"message": {"content": "SEGREDO-DA-RESPOSTA {"}}

    with pytest.raises(LLMInvalidResponse) as falha:
        _completar(_provedor(httpx2.Response(200, json=corpo)))

    assert "SEGREDO-DA-RESPOSTA" not in str(falha.value)
    assert falha.value.__cause__ is None
    assert falha.value.__suppress_context__ is True


def test_proxy_do_ambiente_nao_recebe_as_mensagens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")

    provedor = OllamaProvider(base_url="http://127.0.0.1:1", model="qwen")

    assert provedor._client.trust_env is False


def test_settings_recusam_localhost() -> None:
    with pytest.raises(ValueError, match=r"127\.0\.0\.1"):
        LLMSettings(_env_file=None, ollama_url="http://LOCALHOST:11434")  # type: ignore[call-arg]


def test_settings_tem_os_valores_medidos_no_spike(monkeypatch: pytest.MonkeyPatch) -> None:
    for nome in ("OLLAMA_URL", "OLLAMA_MODEL", "OLLAMA_NUM_CTX", "OLLAMA_KEEP_ALIVE"):
        monkeypatch.delenv(f"OPSPILOT_{nome}", raising=False)

    settings = LLMSettings(_env_file=None)  # type: ignore[call-arg]

    assert settings.ollama_url == "http://127.0.0.1:11434"
    assert settings.ollama_model == "qwen2.5:7b"
    assert settings.ollama_num_ctx == 8192
    assert settings.ollama_keep_alive == "1h"


def test_from_settings_usa_a_configuracao() -> None:
    settings = LLMSettings(  # type: ignore[call-arg]
        _env_file=None,
        ollama_url="http://127.0.0.1:1",
        ollama_model="outro",
        ollama_keep_alive="5m",
        ollama_num_ctx=2048,
        llm_connect_timeout_s=1,
        llm_request_timeout_s=2,
        llm_warm_up_timeout_s=3,
    )

    with OllamaProvider.from_settings(settings) as provedor:
        assert provedor._model == "outro"
        assert provedor._keep_alive == "5m"
        assert provedor._context_tokens == 2048
        assert provedor._connect_timeout_s == 1
        assert provedor._request_timeout_s == 2
        assert provedor._warm_up_timeout_s == 3
        assert str(provedor._client.base_url).startswith("http://127.0.0.1:1")

    assert provedor._client.is_closed
