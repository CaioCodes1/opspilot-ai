"""A classificação de ponta a ponta no modelo de verdade. Só roda com `pytest -m ollama`.

Não mede qualidade (para isso existe `evals/`): confere se o caminho inteiro funciona e se o
modelo real cumpre o contrato que o Fake supõe que ele cumpre.
"""

import pytest

from app.agent.classification import classify_request
from app.core.config import LLMSettings
from app.domain.enums import RequestCategory, Urgency
from app.llm.ollama import OllamaProvider

pytestmark = pytest.mark.ollama


def test_classifica_de_verdade_e_a_urgencia_continua_da_regra() -> None:
    with OllamaProvider.from_settings(LLMSettings()) as provedor:
        resultado = classify_request(provedor, "O elevador parou com gente presa dentro.")

    assert resultado.category in RequestCategory
    assert resultado.urgency is Urgency.HIGH
    assert resultado.input_tokens > 0
    assert resultado.output_tokens > 0
    assert resultado.attempts == 1


def test_o_teto_de_saida_cabe_a_resposta_mais_longa() -> None:
    # `suporte_tecnico` é o rótulo mais longo. Se o teto cortar, vira resposta inválida.
    with OllamaProvider.from_settings(LLMSettings()) as provedor:
        resultado = classify_request(provedor, "A bomba da garagem quebrou.")

    assert resultado.output_tokens < 64


def test_mensagem_no_limite_do_banco_nao_e_cortada() -> None:
    # Se o Ollama cortasse o prompt, a contagem de tokens de entrada não cresceria com o texto.
    frase = "A bomba da garagem está fazendo um barulho estranho desde ontem. "
    with OllamaProvider.from_settings(LLMSettings()) as provedor:
        curta = classify_request(provedor, frase)
        longa = classify_request(provedor, (frase * 62)[:4000])

    assert longa.input_tokens > curta.input_tokens + 500
