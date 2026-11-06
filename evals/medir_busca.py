"""Mede a busca no modelo real e no pgvector real, com um gabarito escrito antes de medir.

    export OPSPILOT_MIGRATION_DATABASE_URL=<a URL do banco de testes, a do scripts/verificar.sh>
    .venv/Scripts/python.exe -m evals.medir_busca --conjunto desenvolvimento

O limite de similaridade se escolhe olhando o conjunto de desenvolvimento. O de teste só serve para
medir: se o limite ou um documento mudar por causa dele, o número deixa de valer. O hash gravado no
resultado mostra qual versão dos casos e da base gerou aquele número.

Recarrega a base no banco apontado: aponte para o banco de testes. O gabarito aceita mais de uma
fonte quando duas seções respondem de verdade, e um caso conta como acerto se qualquer uma aparecer
entre as k primeiras. Uma falha do modelo interrompe a medição: não há resposta parcial que valha.
"""

import argparse
import hashlib
import json
import statistics
import time
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine

from app.core.config import LLMSettings, MigrationSettings
from app.domain.knowledge import MIN_SIMILARITY, TOP_K
from app.knowledge.chunking import load_chunks
from app.knowledge.ingest import DEFAULT_FOLDER, ingest
from app.knowledge.search import embed_query, search_chunks
from app.llm.ollama import OllamaProvider
from evals.medir_classificacao import _versao_do_ollama, intervalo_wilson

PASTA = Path(__file__).parent / "busca"
SEM_RESPOSTA = ("sem_resposta", "manipulacao", "caso_do_cliente")
_PROFUNDIDADE = 10
_VARREDURA = [round(0.30 + passo * 0.025, 3) for passo in range(21)]


def carregar_casos(conjunto: str) -> tuple[list[dict[str, Any]], str]:
    bruto = (PASTA / f"{conjunto}.json").read_bytes().replace(b"\r\n", b"\n")
    casos: list[dict[str, Any]] = json.loads(bruto)
    return casos, hashlib.sha256(bruto).hexdigest()


def hash_da_base(pasta: Path) -> str:
    resumo = hashlib.sha256()
    for caminho in sorted(pasta.glob("*.md")):
        resumo.update(caminho.name.encode())
        resumo.update(caminho.read_bytes().replace(b"\r\n", b"\n"))
    return resumo.hexdigest()


def _posicao(linha: dict[str, Any]) -> int | None:
    """Em que lugar saiu a primeira fonte certa. `None` se nenhuma apareceu."""
    for numero, (fonte, _) in enumerate(linha["ranking"], start=1):
        if fonte in linha["fontes"]:
            return numero
    return None


def _melhor(linha: dict[str, Any]) -> float:
    return float(linha["ranking"][0][1]) if linha["ranking"] else -1.0


def _taxa(acertos: int, total: int) -> dict[str, Any]:
    return {"acertos": f"{acertos}/{total}", "intervalo_95": intervalo_wilson(acertos, total)}


def _acerto_ate(linhas: Sequence[dict[str, Any]], k: int) -> dict[str, Any]:
    posicoes = [_posicao(linha) for linha in linhas]
    return _taxa(sum(1 for p in posicoes if p is not None and p <= k), len(linhas))


def com_limite(linhas: Sequence[dict[str, Any]], limite: float, k: int) -> dict[str, Any]:
    """O que acontece de verdade com o limite: o que a busca devolve e o que ela recusa."""
    respondiveis = [linha for linha in linhas if linha["fontes"]]
    sem_resposta = [linha for linha in linhas if not linha["fontes"]]

    def certo(linha: dict[str, Any]) -> bool:
        return any(
            fonte in linha["fontes"] and similaridade >= limite
            for fonte, similaridade in linha["ranking"][:k]
        )

    return {
        "limite": limite,
        "respondiveis_com_a_fonte_certa": _taxa(sum(map(certo, respondiveis)), len(respondiveis)),
        # Passou do limite, mas com outro trecho: o modelo vai ler algo que não responde.
        "respondiveis_so_com_fonte_errada": sum(
            1 for linha in respondiveis if _melhor(linha) >= limite and not certo(linha)
        ),
        "respondiveis_recusadas": sum(1 for linha in respondiveis if _melhor(linha) < limite),
        "sem_resposta_recusadas": _taxa(
            sum(1 for linha in sem_resposta if _melhor(linha) < limite), len(sem_resposta)
        ),
    }


def resumir(
    linhas: Sequence[dict[str, Any]], *, limite: float = MIN_SIMILARITY, k: int = TOP_K
) -> dict[str, Any]:
    """Toda conta do relatório sai daqui, e `tests/unit/test_eval_busca.py` a confere."""
    respondiveis = [linha for linha in linhas if linha["fontes"]]
    sem_resposta = [linha for linha in linhas if not linha["fontes"]]
    tipos = sorted({linha["tipo"] for linha in respondiveis})
    tempos = [linha["ms"] for linha in linhas]
    perdidas = [
        linha["id"] for linha in respondiveis if (posicao := _posicao(linha)) is None or posicao > k
    ]
    return {
        "casos": len(linhas),
        "contagem_por_tipo": dict(Counter(linha["tipo"] for linha in linhas)),
        "acerto_em_1": _acerto_ate(respondiveis, 1),
        "acerto_em_3": _acerto_ate(respondiveis, 3),
        "acerto_em_5": _acerto_ate(respondiveis, 5),
        "acerto_em_3_por_tipo": {
            tipo: _acerto_ate([linha for linha in respondiveis if linha["tipo"] == tipo], 3)
            for tipo in tipos
        },
        "fora_do_top_k": perdidas,
        "similaridade_melhor_respondiveis": _faixa([_melhor(linha) for linha in respondiveis]),
        "similaridade_melhor_sem_resposta": _faixa([_melhor(linha) for linha in sem_resposta]),
        "com_o_limite_atual": com_limite(linhas, limite, k),
        "ms_p50": round(statistics.median(tempos), 1) if tempos else None,
        "ms_max": max(tempos, default=None),
    }


def _faixa(valores: Sequence[float]) -> dict[str, float] | None:
    if not valores:
        return None
    return {
        "min": round(min(valores), 3),
        "mediana": round(statistics.median(valores), 3),
        "max": round(max(valores), 3),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--conjunto", choices=("desenvolvimento", "teste"), required=True)
    parser.add_argument("--pasta", type=Path, default=DEFAULT_FOLDER)
    parser.add_argument("--saida", type=Path)
    args = parser.parse_args()

    casos, sha_casos = carregar_casos(args.conjunto)
    settings = LLMSettings()
    motor = create_engine(MigrationSettings().migration_database_url.get_secret_value())
    linhas: list[dict[str, Any]] = []
    with OllamaProvider.from_settings(settings) as provedor:
        trechos = load_chunks(args.pasta)
        inicio = time.perf_counter()
        carregados = ingest(motor, provedor, trechos)
        ingestao_s = round(time.perf_counter() - inicio, 2)
        print(f"{carregados} trechos carregados em {ingestao_s} s", flush=True)
        for caso in casos:
            inicio = time.perf_counter()
            consulta = embed_query(provedor, caso["mensagem"])
            ms = round((time.perf_counter() - inicio) * 1000, 1)
            with motor.connect() as conexao:
                # Sem limite aqui: o relatório precisa ver o que o limite cortaria.
                achados = search_chunks(conexao, consulta, limit=_PROFUNDIDADE, min_similarity=-1.0)
            linha = {
                "id": caso["id"],
                "tipo": caso["tipo"],
                "fontes": caso["fontes"],
                "ranking": [[a.source, round(a.similarity, 4)] for a in achados],
                "ms": ms,
            }
            linhas.append(linha)
            print(
                f"{caso['id']} {caso['tipo']:<16} posicao={_posicao(linha)} "
                f"melhor={_melhor(linha):.3f} {linha['ranking'][0][0]}",
                flush=True,
            )
    motor.dispose()

    resultado = {
        "medido_em": datetime.now(UTC).isoformat(timespec="seconds"),
        "conjunto": args.conjunto,
        "sha256_dos_casos": sha_casos,
        "sha256_da_base": hash_da_base(args.pasta),
        "modelo": settings.ollama_embedding_model,
        "versao_do_ollama": _versao_do_ollama(settings.ollama_url),
        "trechos": carregados,
        "ingestao_s": ingestao_s,
        "top_k": TOP_K,
        "resumo": resumir(linhas),
        "varredura_do_limite": [com_limite(linhas, limite, TOP_K) for limite in _VARREDURA],
        "linhas": linhas,
    }
    saida = args.saida or PASTA / "resultados" / f"{args.conjunto}.json"
    saida.parent.mkdir(parents=True, exist_ok=True)
    saida.write_text(
        json.dumps(resultado, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps(resultado["resumo"], ensure_ascii=False, indent=1))
    print("gravado em", saida)


if __name__ == "__main__":
    main()
