"""Mede se o modelo de chat e o de embeddings convivem na memória.

    .venv/Scripts/python.exe spikes/convivencia.py --saida spikes/resultados/convivencia.json

A pergunta: uma execução do agente alterna chat e busca. Se cada troca recarregar um
modelo do disco, o RAG fica inviável.
"""

import argparse
import json
import math
import statistics
import time
from pathlib import Path
from typing import Any

import httpx2

OLLAMA = "http://127.0.0.1:11434"
CHAT = "qwen2.5:7b"
EMBED = "bge-m3"
CICLOS = 5
OPCOES_CHAT = {"temperature": 0, "seed": 42, "num_ctx": 8192}

TRECHOS = {
    "cobranca": "A segunda via do boleto pode ser solicitada em até 5 dias úteis após o vencimento.",
    "elevador": "O plantão de emergência para elevadores funciona 24 horas, inclusive aos domingos.",
    "cadastro": "A troca de síndico exige a ata da assembleia registrada e o documento do novo síndico.",
    "estorno": "Estornos dependem de aprovação do departamento financeiro e levam até 10 dias.",
    "jardim": "Serviços de jardinagem são contratados à parte, com orçamento prévio.",
}
PERGUNTAS = {
    "Até quando posso pedir outra via da cobrança?": "cobranca",
    "Tem alguém para socorrer o elevador num domingo?": "elevador",
    "O que preciso apresentar para mudar o síndico?": "cadastro",
    "Em quanto tempo devolvem um valor cobrado errado?": "estorno",
    "Vocês cuidam das plantas do condomínio?": "jardim",
}


def estado(cliente: httpx2.Client, rotulo: str) -> dict[str, Any]:
    carregados = [
        {
            "modelo": m["name"],
            "total_mb": m["size"] // 2**20,
            "vram_mb": m["size_vram"] // 2**20,
        }
        for m in cliente.get(f"{OLLAMA}/api/ps").json()["models"]
    ]
    saida = {
        "rotulo": rotulo,
        "carregados": carregados,
    }
    print(json.dumps(saida, ensure_ascii=False), flush=True)
    return saida


def descarregar(cliente: httpx2.Client) -> None:
    for modelo in cliente.get(f"{OLLAMA}/api/ps").json()["models"]:
        nome = modelo["name"]
        rota = "embed" if nome.startswith(EMBED) else "generate"
        chave = "input" if rota == "embed" else "prompt"
        corpo = {"model": nome, "keep_alive": 0, chave: "x", "stream": False}
        if rota == "generate":
            corpo["prompt"] = ""
        cliente.post(f"{OLLAMA}/api/{rota}", json=corpo)
    time.sleep(3)


def conversar(cliente: httpx2.Client) -> dict[str, float]:
    inicio = time.perf_counter()
    resposta = cliente.post(
        f"{OLLAMA}/api/chat",
        json={
            "model": CHAT,
            "stream": False,
            "keep_alive": "30m",
            "options": OPCOES_CHAT,
            "messages": [{"role": "user", "content": "Responda só: ok"}],
        },
    )
    resposta.raise_for_status()
    return {
        "segundos": time.perf_counter() - inicio,
        "carga_s": resposta.json().get("load_duration", 0) / 1e9,
    }


def embutir(
    cliente: httpx2.Client, textos: list[str], opcoes: dict[str, Any] | None = None
) -> tuple[list[list[float]], dict[str, float]]:
    inicio = time.perf_counter()
    corpo: dict[str, Any] = {"model": EMBED, "input": textos, "keep_alive": "30m"}
    if opcoes:
        corpo["options"] = opcoes
    resposta = cliente.post(f"{OLLAMA}/api/embed", json=corpo)
    resposta.raise_for_status()
    dados = resposta.json()
    return dados["embeddings"], {
        "segundos": time.perf_counter() - inicio,
        "carga_s": dados.get("load_duration", 0) / 1e9,
    }


def cosseno(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True)) / (
        math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    )


def ciclos(cliente: httpx2.Client, opcoes: dict[str, Any] | None) -> dict[str, Any]:
    """Alterna busca e chat, como uma execução do agente faria."""
    pares = []
    for _ in range(CICLOS):
        _, busca = embutir(cliente, ["Qual o prazo da segunda via?"], opcoes)
        chat = conversar(cliente)
        pares.append({"embed": busca, "chat": chat})
    return {
        "pares": pares,
        "embed_mediana_s": statistics.median(p["embed"]["segundos"] for p in pares),
        "chat_mediana_s": statistics.median(p["chat"]["segundos"] for p in pares),
        "recargas_chat": sum(1 for p in pares if p["chat"]["carga_s"] > 1),
        "recargas_embed": sum(1 for p in pares if p["embed"]["carga_s"] > 1),
    }


def sanidade_em_portugues(cliente: httpx2.Client, opcoes: dict[str, Any] | None) -> dict[str, Any]:
    """Cinco perguntas sem as palavras do trecho. Sanidade, não avaliação de RAG."""
    chaves = list(TRECHOS)
    vetores, _ = embutir(cliente, list(TRECHOS.values()), opcoes)
    acertos = 0
    detalhes = []
    for pergunta, esperado in PERGUNTAS.items():
        (vetor,), _ = embutir(cliente, [pergunta], opcoes)
        notas = [cosseno(vetor, v) for v in vetores]
        obtido = chaves[notas.index(max(notas))]
        acertos += obtido == esperado
        detalhes.append({"esperado": esperado, "obtido": obtido, "nota": round(max(notas), 3)})
    return {"acertos": acertos, "total": len(PERGUNTAS), "detalhes": detalhes}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--saida", type=Path, required=True)
    args = parser.parse_args()
    saida: dict[str, Any] = {"estados": []}

    with httpx2.Client(timeout=600) as cliente:
        descarregar(cliente)
        saida["estados"].append(estado(cliente, "nada carregado"))

        # Quanto o modelo de embeddings ocupa sozinho, antes de arriscar os dois juntos.
        _, saida["embed_sozinho"] = embutir(cliente, ["teste"])
        saida["estados"].append(estado(cliente, "só embed"))
        descarregar(cliente)

        saida["chat_a_frio"] = conversar(cliente)
        print("chat a frio", saida["chat_a_frio"], flush=True)
        saida["estados"].append(estado(cliente, "só chat"))

        _, saida["embed_a_frio_gpu"] = embutir(cliente, ["teste"])
        print("embed a frio", saida["embed_a_frio_gpu"], flush=True)
        saida["estados"].append(estado(cliente, "chat + embed, padrão"))

        saida["ciclos_padrao"] = ciclos(cliente, None)
        saida["estados"].append(estado(cliente, "depois dos ciclos, padrão"))
        print(
            "padrão", {k: v for k, v in saida["ciclos_padrao"].items() if k != "pares"}, flush=True
        )

        descarregar(cliente)
        conversar(cliente)
        _, saida["embed_a_frio_cpu"] = embutir(cliente, ["teste"], {"num_gpu": 0})
        print("embed CPU a frio", saida["embed_a_frio_cpu"], flush=True)
        saida["estados"].append(estado(cliente, "chat na GPU + embed na CPU"))

        saida["ciclos_cpu"] = ciclos(cliente, {"num_gpu": 0})
        saida["estados"].append(estado(cliente, "depois dos ciclos, embed na CPU"))
        print("CPU", {k: v for k, v in saida["ciclos_cpu"].items() if k != "pares"}, flush=True)

        inicio = time.perf_counter()
        embutir(cliente, list(TRECHOS.values()) * 4, {"num_gpu": 0})
        saida["lote_20_trechos_cpu_s"] = time.perf_counter() - inicio
        print("lote de 20 na CPU", saida["lote_20_trechos_cpu_s"], flush=True)

        saida["sanidade"] = sanidade_em_portugues(cliente, {"num_gpu": 0})
        print("sanidade", saida["sanidade"], flush=True)

    args.saida.parent.mkdir(parents=True, exist_ok=True)
    args.saida.write_text(json.dumps(saida, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
