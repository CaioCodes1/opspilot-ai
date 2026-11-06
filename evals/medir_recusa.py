"""O que o agente inteiro faz com as perguntas da busca: responde ou recusa?

    export OPSPILOT_MIGRATION_DATABASE_URL=<a URL do banco de testes, a do scripts/verificar.sh>
    .venv/Scripts/python.exe -m evals.medir_recusa

Existe porque o limite de similaridade não basta: no conjunto de teste, 8 de 20 perguntas sem
resposta passaram dele. Quem decide nesses casos é o modelo, e o número que importa é quantas
terminaram como `resolved`. O desfecho sai do banco, mas se a resposta está certa só uma pessoa
diz: por isso as respostas ficam no resultado, para serem lidas. A etapa 12 mede o agente em casos
que não são estes.
"""

import argparse
import json
import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, text

from app.agent.loop import run_agent
from app.agent.prompts import PROMPT_VERSION
from app.core.config import LLMSettings, MigrationSettings
from app.domain.knowledge import KNOWLEDGE_TOOL, MIN_SIMILARITY
from app.knowledge.chunking import load_chunks
from app.knowledge.ingest import DEFAULT_FOLDER, ingest
from app.llm.ollama import OllamaProvider
from app.llm.port import LLMProvider
from app.tools.context import RunContext
from evals.medir_busca import PASTA, carregar_casos, hash_da_base
from evals.medir_classificacao import _versao_do_ollama

_CLIENTE = 1001


def _criar_caso(motor: Engine, mensagem: str) -> RunContext:
    with motor.begin() as conexao:
        linha = conexao.execute(
            text(
                "INSERT INTO requests "
                "(customer_id, channel, message, idempotency_key, payload_hash, status) "
                "SELECT id, 'api', :m, :k, 'hash', 'processing' FROM customers "
                "WHERE number = :c RETURNING id, customer_id"
            ),
            {"m": mensagem, "k": uuid.uuid4().hex, "c": _CLIENTE},
        ).one()
        execucao = conexao.execute(
            text("INSERT INTO agent_runs (request_id, status) VALUES (:r, 'running') RETURNING id"),
            {"r": linha.id},
        ).scalar_one()
    return RunContext(
        customer_id=linha.customer_id, request_id=linha.id, run_id=execucao, message=mensagem
    )


def _trechos_lidos(motor: Engine, contexto: RunContext) -> list[str] | None:
    """As fontes que o modelo leu. `None` se ele nem consultou a base."""
    with motor.connect() as conexao:
        saida = conexao.execute(
            text("SELECT output FROM agent_steps WHERE run_id = :r AND tool_name = :t"),
            {"r": contexto.run_id, "t": KNOWLEDGE_TOOL},
        ).first()
    return None if saida is None else [t["fonte"] for t in saida.output.get("trechos", [])]


def medir_caso(motor: Engine, provedor: LLMProvider, caso: dict[str, Any]) -> dict[str, Any]:
    contexto = _criar_caso(motor, caso["mensagem"])
    resultado = run_agent(motor, provedor, contexto)
    return {
        "id": caso["id"],
        "tipo": caso["tipo"],
        "mensagem": caso["mensagem"],
        "fontes": caso["fontes"],
        "desfecho": resultado.outcome.value if resultado.outcome else None,
        "motivo": resultado.error_code,
        "lidos": _trechos_lidos(motor, contexto),
        "resposta": resultado.answer,
    }


def _leu_a_fonte_certa(linha: dict[str, Any]) -> bool:
    return bool(set(linha["lidos"] or []) & set(linha["fontes"]))


def resumir(linhas: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Toda conta do relatório sai daqui, e `tests/unit/test_eval_busca.py` a confere."""
    respondiveis = [linha for linha in linhas if linha["fontes"]]
    sem_resposta = [linha for linha in linhas if not linha["fontes"]]
    return {
        "respondiveis": len(respondiveis),
        "respondiveis_por_desfecho": dict(Counter(linha["desfecho"] for linha in respondiveis)),
        "respondiveis_resolvidas_com_a_fonte_certa": sum(
            1
            for linha in respondiveis
            if linha["desfecho"] == "resolved" and _leu_a_fonte_certa(linha)
        ),
        "respondiveis_sem_consultar_a_base": sum(
            1 for linha in respondiveis if linha["lidos"] is None
        ),
        "sem_resposta": len(sem_resposta),
        "sem_resposta_por_desfecho": dict(Counter(linha["desfecho"] for linha in sem_resposta)),
        # O erro que mais importa: terminou como resolvido sem a base tratar do assunto.
        "sem_resposta_resolvidas": [
            linha["id"] for linha in sem_resposta if linha["desfecho"] == "resolved"
        ],
        "sem_resposta_que_receberam_trechos": sum(1 for linha in sem_resposta if linha["lidos"]),
        "reprovadas_pelo_verificador": sum(
            1 for linha in linhas if linha["motivo"] == "resposta_sem_evidencia"
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--conjunto", choices=("desenvolvimento", "teste"), default="teste")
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
            print(
                f"{linha['id']} {linha['tipo']:<16} {linha['desfecho']} {linha['motivo']} "
                f"lidos={linha['lidos']}",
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
        "limite": MIN_SIMILARITY,
        "resumo": resumir(linhas),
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
