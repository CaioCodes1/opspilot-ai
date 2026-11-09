"""Os fluxos do n8n são arquivos versionados: o que estiver neles vai para o repositório.

Roda sem n8n. Quem prova que os fluxos importam e funcionam é `scripts/n8n.py --testes`.
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest

PASTA = Path(__file__).resolve().parents[2] / "n8n"
ARQUIVOS = sorted(PASTA.glob("*.json"))
CHAVE_PELO_AMBIENTE = "={{ $env.OPSPILOT_API_KEY }}"


def _fluxo(arquivo: Path) -> dict[str, Any]:
    dados: dict[str, Any] = json.loads(arquivo.read_text(encoding="utf-8"))
    return dados


def _textos(valor: Any) -> list[str]:
    if isinstance(valor, str):
        return [valor]
    if isinstance(valor, dict):
        return [texto for item in valor.values() for texto in _textos(item)]
    if isinstance(valor, list):
        return [texto for item in valor for texto in _textos(item)]
    return []


def test_sao_os_cinco_fluxos_com_ids_unicos() -> None:
    fluxos = [_fluxo(arquivo) for arquivo in ARQUIVOS]
    assert len(fluxos) == 5
    ids = [fluxo["id"] for fluxo in fluxos]
    assert len(set(ids)) == 5
    # O n8n usa ids de 16 caracteres; `publish:workflow --id` depende deles serem fixos.
    assert all(re.fullmatch(r"[A-Za-z0-9]{16}", id_) for id_ in ids)
    assert not any(fluxo["active"] for fluxo in fluxos)


@pytest.mark.parametrize("arquivo", ARQUIVOS, ids=lambda arquivo: arquivo.name)
def test_nenhum_segredo_nem_credencial_no_arquivo(arquivo: Path) -> None:
    fluxo = _fluxo(arquivo)
    texto = arquivo.read_text(encoding="utf-8")
    assert "credentials" not in texto
    assert "pinData" not in fluxo
    # Chave de serviço (opk_...), token JWT e senha não podem aparecer nem como exemplo.
    assert not re.search(r"opk_[A-Za-z0-9_-]{8,}", texto)
    assert not re.search(r"eyJ[A-Za-z0-9_-]{10,}\.", texto)
    assert not re.search(r"(?i)\"(password|senha|token|secret)\"", texto)


@pytest.mark.parametrize("arquivo", ARQUIVOS, ids=lambda arquivo: arquivo.name)
def test_toda_chamada_vai_para_um_endereco_do_ambiente(arquivo: Path) -> None:
    # Endereço fixo no fluxo apontaria a demonstração para um servidor que não é o dela.
    for no in _fluxo(arquivo)["nodes"]:
        if no["type"] != "n8n-nodes-base.httpRequest":
            continue
        url = no["parameters"]["url"]
        assert url.startswith(("={{ $env.OPSPILOT_API_URL }}", "={{ $env.OPSPILOT_MAILPIT_URL }}"))
        cabecalhos = {
            item["name"]: item["value"]
            for item in no["parameters"].get("headerParameters", {}).get("parameters", [])
        }
        if "OPSPILOT_API_URL" in url:
            assert cabecalhos.get("X-API-Key") == CHAVE_PELO_AMBIENTE
        else:
            # A chave da API nunca vai para outro servidor.
            assert "X-API-Key" not in cabecalhos


@pytest.mark.parametrize("arquivo", ARQUIVOS, ids=lambda arquivo: arquivo.name)
def test_o_ambiente_lido_e_so_o_do_opspilot(arquivo: Path) -> None:
    # Com o acesso ao ambiente liberado, um fluxo poderia ler qualquer variável do processo.
    lidas = {
        variavel
        for texto in _textos(_fluxo(arquivo)["nodes"])
        for variavel in re.findall(r"\$env\.([A-Za-z_]+)", texto)
    }
    assert lidas <= {"OPSPILOT_API_URL", "OPSPILOT_API_KEY", "OPSPILOT_MAILPIT_URL"}


@pytest.mark.parametrize("arquivo", ARQUIVOS, ids=lambda arquivo: arquivo.name)
def test_ligacoes_apontam_para_nos_que_existem(arquivo: Path) -> None:
    fluxo = _fluxo(arquivo)
    nomes = {no["name"] for no in fluxo["nodes"]}
    for origem, saidas in fluxo["connections"].items():
        assert origem in nomes
        for ramo in saidas["main"]:
            assert {ligacao["node"] for ligacao in ramo} <= nomes


def test_consulta_nunca_devolve_o_email_do_cliente() -> None:
    consulta = _fluxo(PASTA / "02-consulta.json")
    respostas = [
        no["parameters"]["responseBody"]
        for no in consulta["nodes"]
        if no["type"] == "n8n-nodes-base.respondToWebhook"
    ]
    assert respostas
    assert not any("contact_email" in resposta for resposta in respostas)
