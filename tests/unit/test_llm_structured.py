"""A validação do contrato e o limite de tentativas."""

from typing import Literal

import pytest
from pydantic import BaseModel, ConfigDict

from app.llm.fake import FakeLLM, FakeScriptExhausted
from app.llm.port import (
    LLMError,
    LLMInvalidResponse,
    LLMRejected,
    LLMRequestTooLarge,
    LLMTimeout,
    LLMUnavailable,
    Message,
    check_request,
)
from app.llm.structured import StructuredOutcome, request_structured

MENSAGENS = [Message("user", "texto")]
CERTO = {"cor": "azul"}


class Contrato(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cor: Literal["azul", "verde"]


def _pedir(fake: FakeLLM, **opcoes: object) -> StructuredOutcome[Contrato]:
    pausas: list[float] = []
    resultado = request_structured(
        fake,
        MENSAGENS,
        Contrato,
        max_output_tokens=32,
        sleep=pausas.append,
        **opcoes,  # type: ignore[arg-type]
    )
    return resultado


def test_devolve_o_valor_validado() -> None:
    resultado = _pedir(FakeLLM([CERTO], model="qwen"))

    assert resultado.value == Contrato(cor="azul")
    assert resultado.attempts == 1
    assert resultado.model == "qwen"
    assert resultado.input_tokens > 0
    assert resultado.output_tokens > 0
    assert resultado.duration_ms >= 0


def test_o_esquema_enviado_e_o_do_contrato() -> None:
    fake = FakeLLM([CERTO])

    _pedir(fake)

    assert fake.calls[0].schema["properties"]["cor"]["enum"] == ["azul", "verde"]
    assert fake.calls[0].schema["additionalProperties"] is False
    assert fake.calls[0].max_output_tokens == 32


@pytest.mark.parametrize(
    "falha_passageira",
    [
        LLMUnavailable("x"),
        LLMTimeout("x"),
        LLMInvalidResponse("x"),
        "isto não é JSON",
        {"cor": "vermelho"},
        {"cor": "azul", "customer_id": "de-outro-cliente"},
        {},
    ],
)
def test_falha_passageira_e_repetida_e_a_segunda_vale(falha_passageira: object) -> None:
    fake = FakeLLM([falha_passageira, CERTO])  # type: ignore[list-item]

    resultado = _pedir(fake)

    assert resultado.value.cor == "azul"
    assert resultado.attempts == 2
    assert len(fake.calls) == 2


@pytest.mark.parametrize(
    ("resposta", "erro"),
    [
        (LLMUnavailable("x"), LLMUnavailable),
        (LLMTimeout("x"), LLMTimeout),
        ("isto não é JSON", LLMInvalidResponse),
        ({"cor": "vermelho"}, LLMInvalidResponse),
        ({"cor": "azul", "a_mais": 1}, LLMInvalidResponse),
    ],
)
def test_esgotou_as_tentativas_levanta_erro_e_nao_devolve_nada(
    resposta: object, erro: type[LLMError]
) -> None:
    fake = FakeLLM([resposta, resposta, CERTO])  # type: ignore[list-item]

    with pytest.raises(erro):
        _pedir(fake, max_attempts=2)

    # O limite é exato: a terceira resposta, que seria boa, nem foi pedida.
    assert len(fake.calls) == 2


@pytest.mark.parametrize("tentativas", [1, 3, 5])
def test_o_limite_de_tentativas_e_o_configurado(tentativas: int) -> None:
    fake = FakeLLM([LLMUnavailable("x")] * 10)

    with pytest.raises(LLMUnavailable):
        _pedir(fake, max_attempts=tentativas)

    assert len(fake.calls) == tentativas


@pytest.mark.parametrize("definitivo", [LLMRejected("x"), LLMRequestTooLarge("x")])
def test_falha_definitiva_nao_e_repetida(definitivo: LLMError) -> None:
    fake = FakeLLM([definitivo, CERTO])

    with pytest.raises(type(definitivo)):
        _pedir(fake)

    assert len(fake.calls) == 1


@pytest.mark.parametrize("tentativas", [0, -1])
def test_zero_tentativas_e_erro_de_programacao(tentativas: int) -> None:
    fake = FakeLLM([CERTO])

    with pytest.raises(ValueError, match="max_attempts"):
        _pedir(fake, max_attempts=tentativas)

    assert fake.calls == []


def test_a_pausa_so_acontece_entre_tentativas() -> None:
    pausas: list[float] = []
    fake = FakeLLM([LLMUnavailable("x")] * 3)

    with pytest.raises(LLMUnavailable):
        request_structured(
            fake, MENSAGENS, Contrato, max_output_tokens=32, max_attempts=3, sleep=pausas.append
        )

    assert pausas == [1.0, 1.0]


def test_resposta_fora_do_contrato_nao_vaza_no_erro() -> None:
    fake = FakeLLM([{"cor": "SEGREDO-DO-MODELO"}])

    with pytest.raises(LLMInvalidResponse) as falha:
        _pedir(fake, max_attempts=1)

    assert "SEGREDO-DO-MODELO" not in str(falha.value)
    assert falha.value.__cause__ is None
    assert falha.value.__context__ is None


def test_roteiro_acabado_nao_se_disfarca_de_falha_do_modelo() -> None:
    # Um `except LLMError` mais à frente não pode esconder um teste mal escrito.
    assert not issubclass(FakeScriptExhausted, LLMError)

    with pytest.raises(FakeScriptExhausted):
        _pedir(FakeLLM([]))


@pytest.mark.parametrize(
    ("conteudo", "cabe"),
    [
        # 16 de folga por mensagem e 32 de teto de saída: sobram 52 bytes num contexto de 100.
        ("a" * 52, True),
        ("a" * 53, False),
        # O limite é em bytes: "é" ocupa 2. Um token nunca cobre menos de um byte.
        ("é" * 26, True),
        ("é" * 27, False),
    ],
)
def test_o_tamanho_e_conferido_em_bytes(conteudo: str, cabe: bool) -> None:
    pedido = [Message("user", conteudo)]

    if cabe:
        check_request(pedido, context_tokens=100, max_output_tokens=32)
    else:
        with pytest.raises(LLMRequestTooLarge):
            check_request(pedido, context_tokens=100, max_output_tokens=32)
