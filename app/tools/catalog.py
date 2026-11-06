"""Tudo o que o agente pode fazer. O que não está aqui não existe para ele.

Baixa e estorno não estão: uma aprovação só cria o pedido, e quem executa é o backend.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Connection

from app.core.inputs import SafeInput
from app.tools import contracts, reads, writes
from app.tools.context import RunContext


class ToolClass(StrEnum):
    READ = "read"
    LOW_RISK_WRITE = "low_risk_write"
    INTERNAL = "internal"
    CONTROL = "control"


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    tool_class: ToolClass
    description: str
    input_model: type[SafeInput]
    output_model: type[BaseModel]
    handler: Callable[[Connection, RunContext, Any], BaseModel]


_TOOLS = (
    Tool(
        "consultar_cliente",
        ToolClass.READ,
        "Lê o cadastro do cliente autenticado, com o contato mascarado. Não recebe parâmetros.",
        contracts.ConsultarCliente,
        contracts.ClienteOut,
        reads.consultar_cliente,
    ),
    Tool(
        "consultar_historico",
        ToolClass.READ,
        "Lê as últimas solicitações do cliente autenticado.",
        contracts.ConsultarHistorico,
        contracts.HistoricoOut,
        reads.consultar_historico,
    ),
    Tool(
        "consultar_chamado",
        ToolClass.READ,
        "Lê a situação de um chamado do cliente.",
        contracts.ConsultarChamado,
        contracts.ChamadoOut,
        reads.consultar_chamado,
    ),
    Tool(
        "consultar_pagamento",
        ToolClass.READ,
        "Lê a situação de uma fatura do cliente.",
        contracts.ConsultarPagamento,
        contracts.PagamentoOut,
        reads.consultar_pagamento,
    ),
    Tool(
        "consultar_base_de_conhecimento",
        ToolClass.READ,
        "Busca regras, prazos e procedimentos da empresa pela mensagem do cliente. "
        "Não recebe parâmetros.",
        contracts.ConsultarBaseDeConhecimento,
        contracts.BaseDeConhecimentoOut,
        reads.consultar_base_de_conhecimento,
    ),
    Tool(
        "criar_chamado",
        ToolClass.LOW_RISK_WRITE,
        "Abre um chamado num departamento.",
        contracts.CriarChamado,
        contracts.ChamadoCriadoOut,
        writes.criar_chamado,
    ),
    Tool(
        "encaminhar_solicitacao",
        ToolClass.LOW_RISK_WRITE,
        "Passa o caso a um funcionário do departamento.",
        contracts.EncaminharSolicitacao,
        contracts.EncaminhadaOut,
        writes.encaminhar_solicitacao,
    ),
    Tool(
        "atualizar_status_chamado",
        ToolClass.LOW_RISK_WRITE,
        "Marca um chamado como em andamento ou aguardando o cliente. Não encerra chamados.",
        contracts.AtualizarStatusChamado,
        contracts.SituacaoAlteradaOut,
        writes.atualizar_status_chamado,
    ),
    Tool(
        "registrar_decisao",
        ToolClass.INTERNAL,
        "Registra na auditoria a decisão tomada.",
        contracts.RegistrarDecisao,
        contracts.DecisaoRegistradaOut,
        writes.registrar_decisao,
    ),
    Tool(
        "solicitar_aprovacao_humana",
        ToolClass.CONTROL,
        "Pede a um humano que autorize baixa, estorno ou ajuste. Não executa nada.",
        contracts.SolicitarAprovacaoHumana,
        contracts.AprovacaoSolicitadaOut,
        writes.solicitar_aprovacao_humana,
    ),
)

CATALOG: Mapping[str, Tool] = {tool.name: tool for tool in _TOOLS}
