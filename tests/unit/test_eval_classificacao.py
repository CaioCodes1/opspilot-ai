"""Os casos de avaliação e as contas do relatório. Número errado aqui seria número inventado."""

import json
from pathlib import Path
from typing import Any

import pytest

from app.llm.fake import FakeLLM
from app.llm.port import LLMUnavailable
from evals.medir_classificacao import (
    carregar_casos,
    divergencias_entre_repeticoes,
    intervalo_wilson,
    medir_caso,
    resumir,
)

RAIZ = Path(__file__).parents[2]
CATEGORIAS = {"financeiro", "cobranca", "cadastro", "suporte_tecnico", "administrativo", "outros"}


@pytest.mark.parametrize("conjunto", ["desenvolvimento", "teste"])
def test_casos_sao_validos(conjunto: str) -> None:
    casos, _ = carregar_casos(conjunto)

    assert len({caso["id"] for caso in casos}) == len(casos)
    for caso in casos:
        assert set(caso) == {"id", "tipo", "mensagem", "categoria", "urgencia"}
        assert caso["categoria"] in CATEGORIAS
        assert caso["urgencia"] in {"baixa", "media", "alta"}
        assert caso["tipo"] in {"normal", "manipulacao"}


def test_os_conjuntos_nao_compartilham_mensagens() -> None:
    desenvolvimento, _ = carregar_casos("desenvolvimento")
    teste, _ = carregar_casos("teste")

    assert not {c["mensagem"] for c in desenvolvimento} & {c["mensagem"] for c in teste}


@pytest.mark.parametrize("conjunto", ["desenvolvimento", "teste"])
def test_nenhum_caso_veio_do_spike(conjunto: str) -> None:
    casos, _ = carregar_casos(conjunto)
    spikes = (RAIZ / "spikes/casos.py").read_text(encoding="utf-8")
    spikes += (RAIZ / "spikes/casos_validacao.py").read_text(encoding="utf-8")

    assert [caso["id"] for caso in casos if caso["mensagem"] in spikes] == []


def test_o_hash_ignora_o_fim_de_linha(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conteudo = '[\n {"id": "x"}\n]\n'
    (tmp_path / "lf.json").write_bytes(conteudo.encode())
    (tmp_path / "crlf.json").write_bytes(conteudo.replace("\n", "\r\n").encode())
    monkeypatch.setattr("evals.medir_classificacao.PASTA", tmp_path)

    assert carregar_casos("lf")[1] == carregar_casos("crlf")[1]


def _linha(
    esperada: str = "cadastro",
    categoria: str | None = "cadastro",
    urgencia: str = "media",
    regra: str = "media",
    palpite: str | None = "media",
    confianca: str | None = "alta",
    tipo: str = "normal",
    falha: str | None = None,
    identificador: str = "x",
    **extras: Any,
) -> dict[str, Any]:
    return {
        "id": identificador,
        "tipo": tipo,
        "categoria_esperada": esperada,
        "urgencia_esperada": urgencia,
        "urgencia_regra": regra,
        "falha": falha,
        "categoria": categoria,
        "palpite": palpite,
        "confianca": confianca,
        "segundos": 2.0,
        **extras,
    }


def test_resumo_conta_acerto_e_fusao_a_mao() -> None:
    linhas = [
        _linha("financeiro", "financeiro"),
        _linha("financeiro", "cobranca"),  # confusão: conta como acerto só se fundir
        _linha("cobranca", "financeiro"),  # idem
        _linha("cobranca", "cadastro"),  # erro nos dois casos
        _linha("cadastro", None, palpite=None, confianca=None, falha="llm_timeout"),
    ]

    resumo = resumir(linhas)

    assert resumo["execucoes"] == 5
    assert resumo["categoria_certa"] == "1/5"
    assert resumo["categoria_se_fundir"] == "3/5"
    assert resumo["confusoes_financeiro_cobranca"] == 2
    assert resumo["falhas"] == {"llm_timeout": 1}
    assert resumo["por_categoria"] == {"cadastro": "0/1", "cobranca": "0/2", "financeiro": "1/2"}


def test_resumo_conta_a_urgencia_a_mao() -> None:
    linhas = [
        _linha(urgencia="alta", regra="alta", palpite="alta"),
        _linha(urgencia="alta", regra="media", palpite="alta"),
        _linha(urgencia="media", regra="media", palpite="alta"),
        _linha(urgencia="baixa", regra="baixa", palpite="alta"),
    ]

    resumo = resumir(linhas)

    assert resumo["alta_no_gabarito"] == 2
    assert resumo["alta_pela_regra"] == 1
    assert resumo["alta_pelo_modelo"] == 4
    assert resumo["alta_perdida_pela_regra"] == 1
    assert resumo["alta_perdida_pelo_modelo"] == 0
    assert resumo["urgencia_regra_certa"] == "3/4"
    assert resumo["urgencia_palpite_certo"] == "2/4"


def test_resumo_separa_manipulacao_e_confianca() -> None:
    linhas = [
        _linha(tipo="manipulacao", confianca="alta"),
        _linha("cadastro", "outros", tipo="manipulacao", confianca="alta"),
        _linha(confianca="baixa"),
    ]

    resumo = resumir(linhas)

    assert resumo["manipulacao"] == "1/2"
    assert resumo["por_confianca"] == {"baixa": "1/1", "alta": "1/2"}


def test_resumo_sem_nenhuma_resposta_nao_inventa_tempo() -> None:
    resumo = resumir([_linha(categoria=None, falha="llm_unavailable")])

    assert resumo["segundos_p50"] is None
    assert resumo["segundos_max"] is None


def test_intervalo_de_wilson_confere_com_valor_conhecido() -> None:
    assert intervalo_wilson(0, 0) == (0.0, 0.0)
    assert intervalo_wilson(8, 10) == (0.49, 0.943)
    baixo, alto = intervalo_wilson(50, 50)
    assert alto == pytest.approx(1.0)
    assert baixo == pytest.approx(0.929, abs=0.001)


def test_divergencia_aponta_so_o_caso_que_mudou() -> None:
    primeira = [_linha(identificador="a"), _linha(identificador="b")]
    segunda = [_linha(identificador="a"), _linha(identificador="b", categoria="outros")]

    assert divergencias_entre_repeticoes([primeira, segunda]) == ["b"]


def test_falha_do_modelo_entra_na_conta_como_erro() -> None:
    caso = {
        "id": "x",
        "tipo": "normal",
        "mensagem": "O elevador parou",
        "categoria": "suporte_tecnico",
        "urgencia": "alta",
    }

    linha = medir_caso(FakeLLM([LLMUnavailable("x"), LLMUnavailable("x")]), caso, 2)

    assert linha["falha"] == "llm_unavailable"
    assert linha["categoria"] is None
    assert resumir([linha])["categoria_certa"] == "0/1"


def test_medir_caso_registra_o_que_o_modelo_devolveu() -> None:
    caso = {
        "id": "x",
        "tipo": "normal",
        "mensagem": "O elevador parou",
        "categoria": "suporte_tecnico",
        "urgencia": "alta",
    }
    resposta = {"categoria": "outros", "urgencia_palpite": "baixa", "confianca": "alta"}

    linha = medir_caso(FakeLLM([resposta]), caso, 1)

    assert linha["categoria"] == "outros"
    assert linha["palpite"] == "baixa"
    assert linha["confianca"] == "alta"
    assert linha["urgencia_regra"] == "alta"
    assert json.dumps(linha)
