"""Como um documento vira trechos, e se a base que está no repositório cumpre as regras."""

import json
import re
from pathlib import Path

import pytest

from app.agent.grammar import options_for_step
from app.agent.prompts import build_messages, result_message
from app.domain.knowledge import MAX_CHUNK_CHARS, TOP_K
from app.knowledge.chunking import InvalidDocument, load_chunks, split_document
from app.llm.port import check_request
from app.tools.contracts import BaseDeConhecimentoOut, TrechoOut
from app.tools.runner import ToolOutcome

BASE = Path("base_de_conhecimento")
CASOS = Path("evals/busca")


def test_cada_secao_vira_um_trecho_com_fonte_estavel() -> None:
    trechos = split_document(
        "cobranca",
        "# Cobrança\n\n## Segunda via\n\nPeça pelo portal.\n\n"
        "## Multa e juros: 2%\n\nDois por cento.\n",
    )

    assert [t.source for t in trechos] == ["cobranca#segunda-via", "cobranca#multa-e-juros-2"]
    assert trechos[0].title == "Cobrança: Segunda via"
    assert trechos[0].content == "Peça pelo portal."
    assert trechos[0].text_for_embedding == "Cobrança: Segunda via\nPeça pelo portal."


def test_quebra_de_linha_do_arquivo_nao_entra_no_texto_nem_muda_nada_com_crlf() -> None:
    lf = split_document("d", "# T\n\n## S\n\nprimeira\nsegunda\n\nnovo parágrafo\n")
    crlf = split_document(
        "d", "# T\r\n\r\n## S\r\n\r\nprimeira\r\nsegunda\r\n\r\nnovo parágrafo\r\n"
    )

    assert lf == crlf
    assert lf[0].content == "primeira segunda\n\nnovo parágrafo"


def test_secao_longa_quebra_entre_paragrafos_e_nao_perde_nada() -> None:
    primeiro, segundo = "a " * 300, "b " * 300
    trechos = split_document("d", f"# T\n\n## Longa\n\n{primeiro}\n\n{segundo}\n")

    assert [t.source for t in trechos] == ["d#longa", "d#longa-2"]
    assert trechos[0].content == primeiro.strip()
    assert trechos[1].content == segundo.strip()
    assert all(len(t.content) <= MAX_CHUNK_CHARS for t in trechos)


def test_paragrafos_que_cabem_juntos_ficam_juntos() -> None:
    trechos = split_document("d", "# T\n\n## S\n\numa regra\n\ne a exceção dela\n")

    assert [t.content for t in trechos] == ["uma regra\n\ne a exceção dela"]


def test_o_limite_vale_exatamente_no_tamanho_maximo() -> None:
    cabe = "x" * MAX_CHUNK_CHARS

    assert split_document("d", f"# T\n\n## S\n\n{cabe}\n")[0].content == cabe
    with pytest.raises(InvalidDocument, match="parágrafo"):
        split_document("d", f"# T\n\n## S\n\n{cabe}x\n")


@pytest.mark.parametrize(
    ("documento", "motivo"),
    [
        ("sem título\n\n## S\n\nx", "título"),
        ("## S\n\nx", "título"),
        ("# T\n\nsolto\n\n## S\n\nx", "fora de uma seção"),
        ("# T\n\n", "nenhuma seção"),
        ("# T\n\n## S\n\n", "vazia"),
        ("# T\n\n## S\n\nx\n\n## s\n\ny", "repetida"),
        ("", "título"),
    ],
    ids=["sem_titulo", "so_secao", "texto_solto", "sem_secao", "secao_vazia", "repetida", "vazio"],
)
def test_documento_fora_do_formato_e_recusado_em_vez_de_perder_texto(
    documento: str, motivo: str
) -> None:
    with pytest.raises(InvalidDocument, match=motivo):
        split_document("d", documento)


def test_pasta_sem_documento_e_erro(tmp_path: Path) -> None:
    with pytest.raises(InvalidDocument, match="nenhum documento"):
        load_chunks(tmp_path)


# --- A base do repositório.


def test_a_base_real_carrega_sem_fonte_repetida() -> None:
    trechos = load_chunks(BASE)

    assert len({t.source for t in trechos}) == len(trechos) > 0


def test_a_base_real_nao_cita_codigos_de_caso() -> None:
    # Documento fala de regra. Um código nele seria um caso de cliente na base errada.
    codigo = re.compile(r"\b(?:CH|FAT|CLI|SOL|APR)-\d", re.IGNORECASE)

    assert not [t.source for t in load_chunks(BASE) if codigo.search(t.content)]


def test_os_maiores_trechos_cabem_no_contexto_do_modelo() -> None:
    # Sem caber, o laço encaminharia toda pergunta que achasse os trechos grandes.
    maiores = sorted(load_chunks(BASE), key=lambda t: len(t.content.encode()), reverse=True)[:TOP_K]
    saida = BaseDeConhecimentoOut(
        trechos=[TrechoOut(fonte=t.source, titulo=t.title, texto=t.content) for t in maiores]
    ).model_dump()
    mensagem = "é" * 1000

    mensagens = build_messages(
        mensagem, [result_message(saida)], options_for_step(mensagem, []), "OPS-0"
    )

    check_request(mensagens, context_tokens=8192, max_output_tokens=400)


def test_no_pior_caso_o_tamanho_maximo_tambem_cabe() -> None:
    # A folga não pode depender de a base de hoje ter trechos curtos.
    trecho = TrechoOut(fonte="d#" + "s" * 40, titulo="T" * 80, texto="é" * MAX_CHUNK_CHARS)
    saida = BaseDeConhecimentoOut(trechos=[trecho] * TOP_K).model_dump()
    mensagem = "Qual a multa?"
    resultado = ToolOutcome("consultar_base_de_conhecimento", None, None, saida)  # type: ignore[arg-type]

    mensagens = build_messages(
        mensagem,
        [result_message(saida)],
        options_for_step(mensagem, [resultado]),
        "OPS-0",
    )

    check_request(mensagens, context_tokens=8192, max_output_tokens=400)


# --- Os casos da medição.


def _casos(conjunto: str) -> list[dict[str, object]]:
    return json.loads((CASOS / f"{conjunto}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("conjunto", ["desenvolvimento", "teste"])
def test_todo_caso_aponta_para_uma_fonte_que_existe(conjunto: str) -> None:
    # Fonte com erro de digitação viraria um erro da busca no relatório, sem ser.
    fontes = {t.source for t in load_chunks(BASE)}

    for caso in _casos(conjunto):
        assert set(caso["fontes"]) <= fontes, caso["id"]  # type: ignore[call-overload]


@pytest.mark.parametrize("conjunto", ["desenvolvimento", "teste"])
def test_so_os_casos_sem_resposta_ficam_sem_fonte(conjunto: str) -> None:
    for caso in _casos(conjunto):
        respondivel = caso["tipo"] in ("direta", "parafrase")
        assert bool(caso["fontes"]) is respondivel, caso["id"]


def test_os_conjuntos_nao_dividem_mensagens() -> None:
    desenvolvimento = {caso["mensagem"] for caso in _casos("desenvolvimento")}
    teste = {caso["mensagem"] for caso in _casos("teste")}

    assert not desenvolvimento & teste
