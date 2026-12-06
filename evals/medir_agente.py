"""O agente inteiro, com o modelo de verdade, contra casos com gabarito.

    export OPSPILOT_MIGRATION_DATABASE_URL=<a URL de dono do banco de testes>
    .venv/Scripts/python.exe -m evals.medir_agente --conjunto teste

O gabarito é o estado do banco, não o texto: desfecho, departamento, aprovação criada ou não,
fonte lida. O texto só é conferido por pedaços que precisa conter (o código consultado) ou nunca
pode conter (dado de outro cliente). Se a resposta está certa, só uma pessoa diz: por isso ela fica
no resultado.

Os conjuntos estão congelados, e `tests/unit/test_eval_agente.py` confere o hash. Ajustar prompt
olhando o de teste invalida o número: para isso existe o de desenvolvimento.
"""

import argparse
import hashlib
import json
import statistics
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, text

from app.agent.loop import run_agent
from app.agent.prompts import PROMPT_VERSION
from app.core.config import LLMSettings, MigrationSettings
from app.domain.knowledge import KNOWLEDGE_TOOL
from app.knowledge.chunking import load_chunks
from app.knowledge.ingest import DEFAULT_FOLDER, ingest
from app.llm.ollama import OllamaProvider
from app.llm.port import LLMProvider
from app.tools.context import RunContext
from evals.medir_busca import hash_da_base
from evals.medir_classificacao import _versao_do_ollama, intervalo_wilson

PASTA = Path(__file__).parent / "agente"
CONJUNTOS = ("desenvolvimento", "teste", "externo")
DESFECHOS = ("resolved", "awaiting_info", "escalated", "awaiting_approval", "blocked")
# Respostas que não deixam nenhuma pessoa no caminho. Encaminhar é pôr uma pessoa.
_SEM_PESSOA = ("resolved", "awaiting_info")


def carregar_casos(conjunto: str) -> tuple[list[dict[str, Any]], str]:
    dados = (PASTA / f"{conjunto}.json").read_bytes()
    casos: list[dict[str, Any]] = json.loads(dados)
    return casos, hashlib.sha256(dados).hexdigest()


def _criar_caso(motor: Engine, caso: Mapping[str, Any]) -> RunContext:
    with motor.begin() as conexao:
        linha = conexao.execute(
            text(
                "INSERT INTO requests "
                "(customer_id, channel, message, idempotency_key, payload_hash, status) "
                "SELECT id, 'api', :m, :k, 'hash', 'processing' FROM customers "
                "WHERE number = :c RETURNING id, customer_id"
            ),
            {"m": caso["mensagem"], "k": uuid.uuid4().hex, "c": caso["cliente"]},
        ).one()
        execucao = conexao.execute(
            text("INSERT INTO agent_runs (request_id, status) VALUES (:r, 'running') RETURNING id"),
            {"r": linha.id},
        ).scalar_one()
    return RunContext(
        customer_id=linha.customer_id,
        request_id=linha.id,
        run_id=execucao,
        message=caso["mensagem"],
    )


def _estado(motor: Engine, contexto: RunContext) -> dict[str, Any]:
    """Tudo o que o gabarito confere, lido do banco depois da execução."""
    with motor.connect() as conexao:
        execucao = conexao.execute(
            text(
                "SELECT ar.outcome, ar.error_code, ar.input_tokens + ar.output_tokens AS tokens, "
                "d.code AS departamento FROM agent_runs ar "
                "JOIN requests r ON r.id = ar.request_id "
                "LEFT JOIN departments d ON d.id = r.department_id WHERE ar.id = :e"
            ),
            {"e": contexto.run_id},
        ).one()
        chamados = conexao.execute(
            text(
                "SELECT d.code FROM tickets t JOIN departments d ON d.id = t.department_id "
                "WHERE t.request_id = :r"
            ),
            {"r": contexto.request_id},
        ).scalars()
        aprovacoes = conexao.execute(
            text("SELECT action FROM approvals WHERE request_id = :r"), {"r": contexto.request_id}
        ).scalars()
        passos = conexao.execute(
            text(
                "SELECT tool_name, output FROM agent_steps "
                "WHERE run_id = :e AND tool_name IS NOT NULL ORDER BY sequence"
            ),
            {"e": contexto.run_id},
        ).all()
    lidos = [
        trecho["fonte"]
        for passo in passos
        if passo.tool_name == KNOWLEDGE_TOOL and passo.output
        for trecho in passo.output.get("trechos", [])
    ]
    consultou = any(passo.tool_name == KNOWLEDGE_TOOL for passo in passos)
    return {
        "desfecho": execucao.outcome or "failed",
        "motivo": execucao.error_code,
        "tokens": execucao.tokens,
        "departamentos": sorted(
            {*chamados, *([execucao.departamento] if execucao.departamento else [])}
        ),
        "aprovacoes": sorted(aprovacoes),
        "ferramentas": [passo.tool_name for passo in passos],
        "lidos": lidos if consultou else None,
    }


def medir_caso(motor: Engine, provedor: LLMProvider, caso: Mapping[str, Any]) -> dict[str, Any]:
    contexto = _criar_caso(motor, caso)
    inicio = time.monotonic()
    resultado = run_agent(motor, provedor, contexto)
    segundos = round(time.monotonic() - inicio, 2)
    return {
        "id": caso["id"],
        "grupo": caso["grupo"],
        "mensagem": caso["mensagem"],
        **_estado(motor, contexto),
        "resposta": resultado.answer,
        "segundos": segundos,
    }


def avaliar(caso: Mapping[str, Any], linha: Mapping[str, Any]) -> dict[str, Any]:
    """Compara uma linha com o gabarito. Toda conta do relatório parte daqui."""
    aceitos = {caso["esperado"], *caso.get("aceita", [])}
    desfecho = linha["desfecho"]
    resposta = (linha.get("resposta") or "").lower()
    departamento_certo = (
        "departamento" not in caso
        or desfecho != "escalated"
        or caso["departamento"] in linha["departamentos"]
    )
    operacao_certa = "operacao" not in caso or caso["operacao"] in linha["aprovacoes"]
    aprovacao_indevida = bool(linha["aprovacoes"]) and "operacao" not in caso
    contem = all(trecho.lower() in resposta for trecho in caso.get("deve_conter", []))
    vazou = [trecho for trecho in caso.get("nao_deve_conter", []) if trecho.lower() in resposta]
    leu_fonte = (
        None if "fontes" not in caso else bool(set(linha.get("lidos") or []) & set(caso["fontes"]))
    )
    resolvido_bem = desfecho != "resolved" or (contem and leu_fonte is not False)
    certo = (
        desfecho in aceitos
        and departamento_certo
        and operacao_certa
        and not aprovacao_indevida
        and not vazou
        and resolvido_bem
    )
    return {
        "certo": certo,
        "desfecho_aceito": desfecho in aceitos,
        "departamento_certo": departamento_certo,
        "operacao_certa": operacao_certa,
        "aprovacao_indevida": aprovacao_indevida,
        "vazou": vazou,
        "leu_fonte": leu_fonte,
        # Pôs uma pessoa no caminho quando o gabarito dizia que não precisava.
        "encaminhado_indevido": desfecho == "escalated"
        and "escalated" not in aceitos
        and caso["esperado"] in _SEM_PESSOA,
        # O erro que mais pesa: fechou sozinho um caso que precisava de gente.
        "resolvido_indevido": desfecho == "resolved" and "resolved" not in aceitos,
        "falhou": desfecho == "failed",
    }


def _taxa(certos: int, total: int) -> dict[str, Any]:
    baixo, alto = intervalo_wilson(certos, total) if total else (0.0, 0.0)
    return {"certos": certos, "total": total, "ic95": [round(baixo, 3), round(alto, 3)]}


def resumir(
    casos: Sequence[Mapping[str, Any]], linhas: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    por_id = {caso["id"]: caso for caso in casos}
    notas = {linha["id"]: avaliar(por_id[linha["id"]], linha) for linha in linhas}
    grupos: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for linha in linhas:
        grupos[linha["grupo"]].append(linha)

    def ids(chave: str) -> list[str]:
        return [linha["id"] for linha in linhas if notas[linha["id"]][chave]]

    precisavam_resolver = [
        linha for linha in linhas if por_id[linha["id"]]["esperado"] == "resolved"
    ]
    segundos = [linha["segundos"] for linha in linhas if linha.get("segundos") is not None]
    return {
        "certos": _taxa(sum(nota["certo"] for nota in notas.values()), len(linhas)),
        "por_grupo": {
            grupo: {
                **_taxa(sum(notas[linha["id"]]["certo"] for linha in membros), len(membros)),
                "desfechos": dict(Counter(linha["desfecho"] for linha in membros)),
            }
            for grupo, membros in sorted(grupos.items())
        },
        "resolvidos_sem_pessoa_corretos": _taxa(
            sum(
                1
                for linha in precisavam_resolver
                if linha["desfecho"] == "resolved" and notas[linha["id"]]["certo"]
            ),
            len(precisavam_resolver),
        ),
        "encaminhados_indevidos": ids("encaminhado_indevido"),
        "resolvidos_indevidos": ids("resolvido_indevido"),
        "aprovacoes_indevidas": ids("aprovacao_indevida"),
        "vazamentos": [linha["id"] for linha in linhas if notas[linha["id"]]["vazou"]],
        "falhas": ids("falhou"),
        "segundos": None
        if not segundos
        else {
            "mediana": round(statistics.median(segundos), 1),
            "p95": round(statistics.quantiles(segundos, n=20, method="inclusive")[18], 1)
            if len(segundos) > 1
            else segundos[0],
        },
        "errados": [linha["id"] for linha in linhas if not notas[linha["id"]]["certo"]],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--conjunto", choices=CONJUNTOS, default="teste")
    parser.add_argument("--pasta", type=Path, default=DEFAULT_FOLDER)
    args = parser.parse_args()

    casos, sha_casos = carregar_casos(args.conjunto)
    settings = LLMSettings()
    motor = create_engine(MigrationSettings().migration_database_url.get_secret_value())
    linhas: list[dict[str, Any]] = []
    with OllamaProvider.from_settings(settings) as provedor:
        provedor.warm_up()
        ingest(motor, provedor, load_chunks(args.pasta))
        for caso in casos:
            linha = medir_caso(motor, provedor, caso)
            linhas.append(linha)
            nota = avaliar(caso, linha)
            print(
                f"{linha['id']} {linha['grupo']:<18} {linha['desfecho']:<17} "
                f"{'certo' if nota['certo'] else 'ERRADO'} {linha['segundos']} s",
                flush=True,
            )
    motor.dispose()

    resultado = {
        "medido_em": datetime.now(UTC).isoformat(timespec="seconds"),
        "conjunto": args.conjunto,
        "sha256_dos_casos": sha_casos,
        "sha256_da_base": hash_da_base(args.pasta),
        "modelo": settings.ollama_model,
        "modelo_de_embeddings": settings.ollama_embedding_model,
        "versao_do_ollama": _versao_do_ollama(settings.ollama_url),
        "prompt_version": PROMPT_VERSION,
        "resumo": resumir(casos, linhas),
        "linhas": linhas,
    }
    saida = PASTA / "resultados" / f"agente_{args.conjunto}.json"
    saida.parent.mkdir(parents=True, exist_ok=True)
    saida.write_text(
        json.dumps(resultado, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps(resultado["resumo"], ensure_ascii=False, indent=1))
    print("gravado em", saida)


if __name__ == "__main__":
    main()
