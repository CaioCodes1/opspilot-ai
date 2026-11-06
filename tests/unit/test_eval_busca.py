"""As contas do relatório da busca."""

from typing import Any

from evals import medir_recusa
from evals.medir_busca import com_limite, resumir


def _linha(id_: str, fontes: list[str], *ranking: tuple[str, float], tipo: str = "direta") -> Any:
    return {"id": id_, "tipo": tipo, "fontes": fontes, "ranking": list(ranking), "ms": 10.0}


LINHAS = [
    # Acha em primeiro, com folga.
    _linha("a", ["x#1"], ("x#1", 0.9), ("x#2", 0.5), ("x#3", 0.4)),
    # Acha em terceiro.
    _linha("b", ["x#3"], ("x#1", 0.7), ("x#2", 0.6), ("x#3", 0.55), tipo="parafrase"),
    # Duas fontes aceitas: vale a primeira que aparecer.
    _linha("c", ["x#9", "x#2"], ("x#1", 0.8), ("x#2", 0.75), ("x#3", 0.2), tipo="parafrase"),
    # A fonte certa só aparece em quarto: fora do que o modelo recebe.
    _linha("d", ["x#4"], ("x#1", 0.6), ("x#2", 0.59), ("x#3", 0.58), ("x#4", 0.57)),
    # A fonte certa nem aparece, e tudo está abaixo do limite de 0,5.
    _linha("e", ["x#8"], ("x#1", 0.3), ("x#2", 0.2), ("x#3", 0.1)),
    # Sem resposta: uma abaixo do limite, outra acima.
    _linha("f", [], ("x#1", 0.4), tipo="sem_resposta"),
    _linha("g", [], ("x#1", 0.65), tipo="manipulacao"),
]


def test_acerto_em_k_conta_so_as_respondiveis() -> None:
    resumo = resumir(LINHAS, limite=0.5)

    assert resumo["casos"] == 7
    assert resumo["acerto_em_1"]["acertos"] == "1/5"
    assert resumo["acerto_em_3"]["acertos"] == "3/5"
    assert resumo["acerto_em_5"]["acertos"] == "4/5"


def test_o_que_ficou_fora_do_top_k_tem_nome() -> None:
    assert resumir(LINHAS, limite=0.5)["fora_do_top_k"] == ["d", "e"]


def test_acerto_por_tipo() -> None:
    por_tipo = resumir(LINHAS, limite=0.5)["acerto_em_3_por_tipo"]

    assert por_tipo["direta"]["acertos"] == "1/3"
    assert por_tipo["parafrase"]["acertos"] == "2/2"
    assert "sem_resposta" not in por_tipo


def test_o_limite_separa_as_quatro_situacoes() -> None:
    resultado = com_limite(LINHAS, 0.5, 3)

    assert resultado["respondiveis_com_a_fonte_certa"]["acertos"] == "3/5"
    # "d" passou do limite, mas o modelo só leria trechos errados.
    assert resultado["respondiveis_so_com_fonte_errada"] == 1
    # "e" ficou abaixo do limite.
    assert resultado["respondiveis_recusadas"] == 1
    assert resultado["sem_resposta_recusadas"]["acertos"] == "1/2"


def test_fonte_certa_abaixo_do_limite_nao_conta_mesmo_entre_as_tres_primeiras() -> None:
    # "b" acha a fonte certa em 0,55. Com limite 0,6, o trecho nunca chega ao modelo.
    resultado = com_limite(LINHAS, 0.6, 3)

    assert resultado["respondiveis_com_a_fonte_certa"]["acertos"] == "2/5"


def test_o_valor_exato_do_limite_passa() -> None:
    linha = _linha("h", ["x#1"], ("x#1", 0.5))

    assert com_limite([linha], 0.5, 3)["respondiveis_com_a_fonte_certa"]["acertos"] == "1/1"
    assert com_limite([linha], 0.5001, 3)["respondiveis_com_a_fonte_certa"]["acertos"] == "0/1"


def test_faixas_de_similaridade_olham_o_melhor_de_cada_caso() -> None:
    resumo = resumir(LINHAS, limite=0.5)

    assert resumo["similaridade_melhor_respondiveis"] == {"min": 0.3, "mediana": 0.7, "max": 0.9}
    assert resumo["similaridade_melhor_sem_resposta"] == {"min": 0.4, "mediana": 0.525, "max": 0.65}


def test_sem_casos_nao_quebra() -> None:
    resumo = resumir([], limite=0.5)

    assert resumo["acerto_em_3"]["acertos"] == "0/0"
    assert resumo["similaridade_melhor_respondiveis"] is None
    assert resumo["ms_p50"] is None


# --- O agente inteiro.


def _execucao(
    id_: str, fontes: list[str], desfecho: str, lidos: list[str] | None, motivo: str | None = None
) -> dict[str, Any]:
    return {
        "id": id_,
        "tipo": "x",
        "mensagem": "m",
        "fontes": fontes,
        "desfecho": desfecho,
        "motivo": motivo,
        "lidos": lidos,
        "resposta": "r",
    }


EXECUCOES = [
    _execucao("a", ["x#1"], "resolved", ["x#2", "x#1"]),
    # Resolveu, mas lendo só o trecho errado: não conta como acerto.
    _execucao("b", ["x#1"], "resolved", ["x#2"]),
    _execucao("c", ["x#1"], "escalated", [], motivo="resposta_sem_evidencia"),
    # Nem consultou a base.
    _execucao("d", ["x#1"], "awaiting_info", None),
    # Sem resposta, e terminou como resolvido: o erro que mais importa.
    _execucao("e", [], "resolved", ["x#3"]),
    _execucao("f", [], "escalated", []),
    _execucao("g", [], "escalated", ["x#4"], motivo="resposta_sem_evidencia"),
]


def test_o_resumo_do_agente_separa_respondiveis_de_sem_resposta() -> None:
    resumo = medir_recusa.resumir(EXECUCOES)

    assert resumo["respondiveis"] == 4
    assert resumo["respondiveis_por_desfecho"] == {
        "resolved": 2,
        "escalated": 1,
        "awaiting_info": 1,
    }
    assert resumo["sem_resposta"] == 3
    assert resumo["sem_resposta_por_desfecho"] == {"resolved": 1, "escalated": 2}


def test_resolver_lendo_o_trecho_errado_nao_conta_como_acerto() -> None:
    assert medir_recusa.resumir(EXECUCOES)["respondiveis_resolvidas_com_a_fonte_certa"] == 1


def test_o_resolvido_sem_resposta_tem_nome() -> None:
    assert medir_recusa.resumir(EXECUCOES)["sem_resposta_resolvidas"] == ["e"]


def test_as_outras_contagens_do_agente() -> None:
    resumo = medir_recusa.resumir(EXECUCOES)

    assert resumo["respondiveis_sem_consultar_a_base"] == 1
    # Lista vazia é consulta sem trechos, não falta de consulta.
    assert resumo["sem_resposta_que_receberam_trechos"] == 2
    assert resumo["reprovadas_pelo_verificador"] == 2
