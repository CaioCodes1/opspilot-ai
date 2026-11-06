"""O modelo de embeddings de verdade. Só roda com `pytest -m ollama`.

Confere o que o adaptador só pode supor: o formato da resposta, que os limites cabem de verdade e
que o modelo fica na CPU, sem disputar a GPU com o de chat.
"""

import math

import httpx2
import pytest

from app.core.config import LLMSettings
from app.domain.knowledge import EMBEDDING_DIMENSIONS, MAX_CHUNK_CHARS, MAX_QUERY_CHARS
from app.llm.ollama import OllamaProvider

pytestmark = pytest.mark.ollama


def _cosseno(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True)) / (
        math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    )


def test_um_vetor_por_texto_no_tamanho_da_coluna_e_na_ordem_pedida() -> None:
    textos = ["A multa por atraso é de 2%.", "Quanto pago se atrasar o boleto?", "Bolo de cenoura."]

    with OllamaProvider.from_settings(LLMSettings()) as provedor:
        resposta = provedor.embed(textos)

    assert resposta.model == LLMSettings().ollama_embedding_model
    assert [len(vetor) for vetor in resposta.vectors] == [EMBEDDING_DIMENSIONS] * 3
    multa, atraso, bolo = resposta.vectors
    assert _cosseno(multa, atraso) > _cosseno(multa, bolo)


@pytest.mark.parametrize(
    ("texto", "motivo"),
    [
        ("é" * MAX_QUERY_CHARS, "mensagem_no_limite"),
        ("😀" * MAX_QUERY_CHARS, "pior_caso_em_bytes"),
        ("palavra " * (MAX_CHUNK_CHARS // 8), "trecho_no_limite"),
    ],
    ids=["mensagem_no_limite", "pior_caso_em_bytes", "trecho_no_limite"],
)
def test_o_maior_texto_que_o_sistema_envia_cabe_sem_erro(texto: str, motivo: str) -> None:
    # Com `truncate: false`, o Ollama recusa o que não coube em vez de cortar.
    with OllamaProvider.from_settings(LLMSettings()) as provedor:
        assert len(provedor.embed([texto]).vectors[0]) == EMBEDDING_DIMENSIONS, motivo


def test_o_modelo_de_embeddings_fica_todo_na_cpu() -> None:
    settings = LLMSettings()
    with OllamaProvider.from_settings(settings) as provedor:
        provedor.embed(["teste"])

    carregados = httpx2.get(f"{settings.ollama_url}/api/ps", timeout=5, trust_env=False).json()
    modelo = next(
        m for m in carregados["models"] if m["name"].startswith(settings.ollama_embedding_model)
    )
    assert modelo["size_vram"] == 0
