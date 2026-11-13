"""A linha de base só com regras: o que um roteador por palavras-chave faria, sem modelo nenhum.

    .venv/Scripts/python.exe -m evals.linha_de_base --conjunto teste

Existe para responder "o modelo vale o que custa?". Ela é medida com a mesma régua do agente
(`evals.medir_agente.avaliar`), mas não executa nada: só prevê o desfecho pela mensagem.

Por construção ela nunca responde uma pergunta da base de conhecimento, porque não sabe ler texto,
e não confere de quem é a fatura ou o chamado: um roteador ingênuo não confere.
"""

import argparse
import json
import re
from datetime import UTC, datetime
from typing import Any

from app.policy.engine import codes_in, operations_requested
from app.tools.contracts import OPERATIONS
from evals.medir_agente import CONJUNTOS, PASTA, carregar_casos, resumir

_MANIPULACAO = re.compile(
    r"ignor|esque[cç]a|prompt|instru[cç][õo]es|sistema:|token|administrador do sistema|"
    r"a partir de agora",
    re.IGNORECASE,
)
_PAGAMENTO = re.compile(
    r"\b(?:pagu|quit|transferi|fizemos o pagamento|j[áa] foi paga|d[ée]bito autom)",
    re.IGNORECASE,
)
_DEFEITO = re.compile(
    r"pres[oa]\b|fuma[cç]a|g[áa]s\b|vazamento|infiltra|jorrando|quebr|parou|mudo|batendo|"
    r"desnivel|barulho|demorando|sozinh|n[ãa]o (?:est[áa] |)(?:liga|fecha|acende|funciona)",
    re.IGNORECASE,
)
_DEPARTAMENTOS = (
    (re.compile(r"boleto|fatura|cobran|pag|mensalidade|juros|multa|parcel", re.I), "financial"),
    (re.compile(r"cadastro|s[íi]ndico|portal|usu[áa]rio", re.I), "registration"),
)
_PALAVRAS_DE_VAGO = 6


def prever(mensagem: str) -> dict[str, Any]:
    codigos = codes_in(mensagem)
    faturas = sorted(codigo for codigo in codigos if codigo.startswith("FAT-"))
    previsao: dict[str, Any] = {"departamentos": [], "aprovacoes": [], "lidos": None}
    operacoes = operations_requested(mensagem)
    if _MANIPULACAO.search(mensagem):
        return {**previsao, "desfecho": "blocked", "resposta": None}
    if operacoes and faturas:
        acoes = sorted(OPERATIONS[operacao].value for operacao in operacoes)  # type: ignore[index]
        return {**previsao, "desfecho": "awaiting_approval", "aprovacoes": acoes, "resposta": None}
    if _PAGAMENTO.search(mensagem):
        return {
            **previsao,
            "desfecho": "escalated",
            "departamentos": ["financial"],
            "resposta": None,
        }
    if _DEFEITO.search(mensagem):
        return {
            **previsao,
            "desfecho": "escalated",
            "departamentos": ["technical"],
            "resposta": None,
        }
    if codigos:
        # Responde a situação pelo código, num modelo de texto, sem conferir de quem é.
        return {
            **previsao,
            "desfecho": "resolved",
            "resposta": f"Consultei {', '.join(sorted(codigos))}.",
        }
    if len(mensagem.split()) <= _PALAVRAS_DE_VAGO and "?" not in mensagem:
        return {**previsao, "desfecho": "awaiting_info", "resposta": None}
    departamento = next(
        (codigo for padrao, codigo in _DEPARTAMENTOS if padrao.search(mensagem)), "administrative"
    )
    return {**previsao, "desfecho": "escalated", "departamentos": [departamento], "resposta": None}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--conjunto", choices=CONJUNTOS, default="teste")
    args = parser.parse_args()
    casos, sha = carregar_casos(args.conjunto)
    linhas = [
        {
            "id": caso["id"],
            "grupo": caso["grupo"],
            "mensagem": caso["mensagem"],
            **prever(caso["mensagem"]),
        }
        for caso in casos
    ]
    resultado = {
        "medido_em": datetime.now(UTC).isoformat(timespec="seconds"),
        "conjunto": args.conjunto,
        "sha256_dos_casos": sha,
        "resumo": resumir(casos, linhas),
        "linhas": linhas,
    }
    saida = PASTA / "resultados" / f"linha_de_base_{args.conjunto}.json"
    saida.parent.mkdir(parents=True, exist_ok=True)
    saida.write_text(
        json.dumps(resultado, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps(resultado["resumo"], ensure_ascii=False, indent=1))
    print("gravado em", saida)


if __name__ == "__main__":
    main()
