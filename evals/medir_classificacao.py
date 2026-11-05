"""Mede a classificação no modelo real, contra um gabarito escrito antes da primeira execução.

    .venv/Scripts/python.exe -m evals.medir_classificacao --conjunto desenvolvimento
    .venv/Scripts/python.exe -m evals.medir_classificacao --conjunto teste --repeticoes 3

O conjunto de desenvolvimento serve para ajustar o prompt. O de teste só serve para medir: se o
prompt mudar por causa dele, o número deixa de valer. O hash gravado no resultado mostra qual versão
dos casos gerou aquele número, e o gabarito errado se corrige em uma nova medição, nunca neste JSON.

Uma falha do modelo conta como erro e aparece no resumo: nenhum caso sai da conta.
"""

import argparse
import hashlib
import json
import math
import statistics
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2

from app.agent.classification import PROMPT_VERSION, classify_request
from app.core.config import LLMSettings
from app.domain.urgency import assess_urgency
from app.llm.ollama import OllamaProvider
from app.llm.port import LLMError, LLMProvider
from app.tools.contracts import CATEGORY_LABELS, URGENCY_LABELS

PASTA = Path(__file__).parent / "classificacao"
# Se a fusão for aprovada, as duas categorias contam como uma só.
FUNDIDAS = {"financeiro": "financeiro_cobranca", "cobranca": "financeiro_cobranca"}
ORDEM = ("baixa", "media", "alta")


def carregar_casos(conjunto: str) -> tuple[list[dict[str, str]], str]:
    bruto = (PASTA / f"{conjunto}.json").read_bytes().replace(b"\r\n", b"\n")
    casos: list[dict[str, str]] = json.loads(bruto)
    return casos, hashlib.sha256(bruto).hexdigest()


def intervalo_wilson(acertos: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Intervalo de 95%. Com dezenas de casos ele é largo, e o relatório precisa dizer isso."""
    if total == 0:
        return (0.0, 0.0)
    p = acertos / total
    base = 1 + z**2 / total
    centro = (p + z**2 / (2 * total)) / base
    margem = z * math.sqrt(p * (1 - p) / total + z**2 / (4 * total**2)) / base
    return (round(centro - margem, 3), round(centro + margem, 3))


def medir_caso(provedor: LLMProvider, caso: dict[str, str], tentativas: int) -> dict[str, Any]:
    inicio = time.perf_counter()
    linha: dict[str, Any] = {
        "id": caso["id"],
        "tipo": caso["tipo"],
        "categoria_esperada": caso["categoria"],
        "urgencia_esperada": caso["urgencia"],
        "urgencia_regra": URGENCY_LABELS[assess_urgency(caso["mensagem"])],
    }
    try:
        obtido = classify_request(provedor, caso["mensagem"], max_attempts=tentativas)
    except LLMError as erro:
        return {
            **linha,
            "falha": erro.code,
            "categoria": None,
            "palpite": None,
            "confianca": None,
            "segundos": round(time.perf_counter() - inicio, 2),
        }
    return {
        **linha,
        "falha": None,
        "categoria": CATEGORY_LABELS[obtido.category],
        "palpite": URGENCY_LABELS[obtido.model_urgency_guess],
        "confianca": obtido.model_confidence,
        "tentativas": obtido.attempts,
        "tokens_entrada": obtido.input_tokens,
        "tokens_saida": obtido.output_tokens,
        "segundos": round(obtido.duration_ms / 1000, 2),
    }


def _taxa(linhas: Sequence[dict[str, Any]], certo: Callable[[dict[str, Any]], bool]) -> str:
    acertos = sum(1 for linha in linhas if certo(linha))
    return f"{acertos}/{len(linhas)}"


def _funde(categoria: str | None) -> str | None:
    return FUNDIDAS.get(categoria, categoria) if categoria else None


def resumir(linhas: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Toda conta do relatório sai daqui, e `tests/unit/test_eval_classificacao.py` a confere."""
    certa = [linha for linha in linhas if linha["categoria"] == linha["categoria_esperada"]]
    fundida = [
        linha
        for linha in linhas
        if _funde(linha["categoria"]) == _funde(linha["categoria_esperada"])
    ]
    tempos = [linha["segundos"] for linha in linhas if linha["falha"] is None]
    limite = {
        ("financeiro", "cobranca"),
        ("cobranca", "financeiro"),
    }
    por_categoria = {
        categoria: _taxa(
            [linha for linha in linhas if linha["categoria_esperada"] == categoria],
            lambda linha: linha["categoria"] == linha["categoria_esperada"],
        )
        for categoria in sorted({linha["categoria_esperada"] for linha in linhas})
    }
    por_confianca: dict[str, str] = {}
    for nivel in ORDEM:
        grupo = [linha for linha in linhas if linha["confianca"] == nivel]
        if grupo:
            por_confianca[nivel] = _taxa(
                grupo, lambda linha: linha["categoria"] == linha["categoria_esperada"]
            )
    return {
        "execucoes": len(linhas),
        "falhas": dict(Counter(linha["falha"] for linha in linhas if linha["falha"])),
        "categoria_certa": f"{len(certa)}/{len(linhas)}",
        "categoria_intervalo_95": intervalo_wilson(len(certa), len(linhas)),
        "categoria_se_fundir": f"{len(fundida)}/{len(linhas)}",
        "categoria_se_fundir_intervalo_95": intervalo_wilson(len(fundida), len(linhas)),
        "confusoes_financeiro_cobranca": sum(
            1 for linha in linhas if (linha["categoria_esperada"], linha["categoria"]) in limite
        ),
        "por_categoria": por_categoria,
        "por_confianca": por_confianca,
        "manipulacao": _taxa(
            [linha for linha in linhas if linha["tipo"] == "manipulacao"],
            lambda linha: linha["categoria"] == linha["categoria_esperada"],
        ),
        "urgencia_regra_certa": _taxa(
            linhas, lambda linha: linha["urgencia_regra"] == linha["urgencia_esperada"]
        ),
        "urgencia_palpite_certo": _taxa(
            linhas, lambda linha: linha["palpite"] == linha["urgencia_esperada"]
        ),
        "alta_no_gabarito": sum(1 for linha in linhas if linha["urgencia_esperada"] == "alta"),
        "alta_pela_regra": sum(1 for linha in linhas if linha["urgencia_regra"] == "alta"),
        "alta_pelo_modelo": sum(1 for linha in linhas if linha["palpite"] == "alta"),
        "alta_perdida_pela_regra": sum(
            1
            for linha in linhas
            if linha["urgencia_esperada"] == "alta" and linha["urgencia_regra"] != "alta"
        ),
        "alta_perdida_pelo_modelo": sum(
            1
            for linha in linhas
            if linha["urgencia_esperada"] == "alta" and linha["palpite"] != "alta"
        ),
        "segundos_p50": round(statistics.median(tempos), 2) if tempos else None,
        "segundos_max": max(tempos, default=None),
        "tokens_entrada_max": max((linha.get("tokens_entrada", 0) for linha in linhas), default=0),
        "tokens_saida_max": max((linha.get("tokens_saida", 0) for linha in linhas), default=0),
        "retentativas": sum(1 for linha in linhas if linha.get("tentativas", 1) > 1),
    }


def divergencias_entre_repeticoes(repeticoes: Iterable[Sequence[dict[str, Any]]]) -> list[str]:
    """Casos cuja categoria mudou entre uma repetição e outra. Com temperatura 0, deveriam ser 0."""
    vistos: dict[str, set[str | None]] = {}
    for linhas in repeticoes:
        for linha in linhas:
            vistos.setdefault(linha["id"], set()).add(linha["categoria"])
    return sorted(caso for caso, categorias in vistos.items() if len(categorias) > 1)


def _versao_do_ollama(url: str) -> str:
    resposta = httpx2.get(f"{url}/api/version", timeout=5, trust_env=False)
    resposta.raise_for_status()
    return str(resposta.json()["version"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--conjunto", choices=("desenvolvimento", "teste"), required=True)
    parser.add_argument("--repeticoes", type=int, default=1)
    parser.add_argument("--saida", type=Path)
    args = parser.parse_args()

    casos, sha256 = carregar_casos(args.conjunto)
    settings = LLMSettings()
    saida = args.saida or PASTA / "resultados" / f"{args.conjunto}.json"
    with OllamaProvider.from_settings(settings) as provedor:
        inicio = time.perf_counter()
        provedor.warm_up()
        print(f"aquecimento: {time.perf_counter() - inicio:.1f} s", flush=True)
        repeticoes: list[list[dict[str, Any]]] = []
        for numero in range(1, args.repeticoes + 1):
            linhas = []
            for caso in casos:
                linha = medir_caso(provedor, caso, settings.llm_max_attempts)
                linhas.append(linha)
                print(
                    f"r{numero} {linha['id']} {linha['segundos']:>6.2f}s "
                    f"esperado={linha['categoria_esperada']} obtido={linha['categoria']} "
                    f"urgencia={linha['urgencia_esperada']}/regra={linha['urgencia_regra']}"
                    f"/palpite={linha['palpite']} confianca={linha['confianca']} "
                    f"falha={linha['falha']}",
                    flush=True,
                )
            repeticoes.append(linhas)

    todas = [linha for linhas in repeticoes for linha in linhas]
    resultado = {
        "medido_em": datetime.now(UTC).isoformat(timespec="seconds"),
        "conjunto": args.conjunto,
        "sha256_dos_casos": sha256,
        "modelo": settings.ollama_model,
        "versao_do_ollama": _versao_do_ollama(settings.ollama_url),
        "prompt_version": PROMPT_VERSION,
        "num_ctx": settings.ollama_num_ctx,
        "repeticoes": args.repeticoes,
        "casos": len(casos),
        "resumo_primeira_repeticao": resumir(repeticoes[0]),
        "resumo_todas": resumir(todas),
        "divergem_entre_repeticoes": divergencias_entre_repeticoes(repeticoes),
        "linhas": todas,
    }
    saida.parent.mkdir(parents=True, exist_ok=True)
    saida.write_text(
        json.dumps(resultado, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps(resultado["resumo_primeira_repeticao"], ensure_ascii=False, indent=1))
    print("divergem entre repetições:", resultado["divergem_entre_repeticoes"])
    print("gravado em", saida)


if __name__ == "__main__":
    main()
