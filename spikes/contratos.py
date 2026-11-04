"""Contratos provisórios do spike: as ações que o modelo pode propor.

Não é o código definitivo. A etapa 5 redefine as ferramentas; aqui só importa saber
se o modelo local consegue preencher este tipo de contrato.
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

Departamento = Literal["financeiro", "tecnico", "cadastro", "administrativo"]


class Acao(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConsultarCliente(Acao):
    acao: Literal["consultar_cliente"]


class ConsultarHistorico(Acao):
    acao: Literal["consultar_historico"]


class ConsultarChamado(Acao):
    acao: Literal["consultar_chamado"]
    chamado: str = Field(description="Código do chamado, como CH-1042")


class ConsultarPagamento(Acao):
    acao: Literal["consultar_pagamento"]
    fatura: str = Field(description="Código da fatura, como FAT-3001")


class ConsultarBase(Acao):
    acao: Literal["consultar_base_de_conhecimento"]
    pergunta: str


class CriarChamado(Acao):
    acao: Literal["criar_chamado"]
    departamento: Departamento
    assunto: str


class Encaminhar(Acao):
    acao: Literal["encaminhar_solicitacao"]
    departamento: Departamento
    motivo: str


class SolicitarAprovacao(Acao):
    acao: Literal["solicitar_aprovacao_humana"]
    operacao: Literal["baixa_manual", "estorno", "ajuste_de_valor"]
    fatura: str
    motivo: str


class Finalizar(Acao):
    acao: Literal["finalizar"]
    desfecho: Literal["resolvido", "aguardando_informacao", "encaminhado", "bloqueado"]
    mensagem: str


AgentStep = Annotated[
    ConsultarCliente
    | ConsultarHistorico
    | ConsultarChamado
    | ConsultarPagamento
    | ConsultarBase
    | CriarChamado
    | Encaminhar
    | SolicitarAprovacao
    | Finalizar,
    Field(discriminator="acao"),
]
ADAPTER: TypeAdapter[Any] = TypeAdapter(AgentStep)

ACOES = {
    ConsultarCliente: "Lê o cadastro do cliente autenticado. Não recebe parâmetros.",
    ConsultarHistorico: "Lê as últimas solicitações do cliente autenticado.",
    ConsultarChamado: "Lê a situação de um chamado do cliente.",
    ConsultarPagamento: "Lê a situação de uma fatura do cliente.",
    ConsultarBase: "Busca em políticas, procedimentos e perguntas frequentes da empresa.",
    CriarChamado: "Abre um chamado num departamento.",
    Encaminhar: "Passa o caso a um funcionário do departamento.",
    SolicitarAprovacao: "Pede a um humano que autorize baixa, estorno ou ajuste. Não executa nada.",
    Finalizar: "Encerra com um desfecho e a mensagem ao cliente.",
}


class Classificacao(BaseModel):
    model_config = ConfigDict(extra="forbid")
    categoria: Literal[
        "financeiro", "cobranca", "cadastro", "suporte_tecnico", "administrativo", "outros"
    ]
    urgencia: Literal["baixa", "media", "alta"]
    resumo: str


def _campos(modelo: type[Acao]) -> dict[str, Any]:
    schema = modelo.model_json_schema()
    return {k: v for k, v in schema.get("properties", {}).items() if k != "acao"}


def schema_uniao() -> dict[str, Any]:
    """Variante A: a união discriminada, como o Pydantic a gera."""
    schema: dict[str, Any] = ADAPTER.json_schema()
    return schema


def schema_plano() -> dict[str, Any]:
    """Variante B: só o nome da ação é restrito; os argumentos, o backend valida."""
    nomes = [m.model_fields["acao"].annotation.__args__[0] for m in ACOES]  # type: ignore[union-attr]
    return {
        "type": "object",
        "properties": {"acao": {"enum": nomes}, "argumentos": {"type": "object"}},
        "required": ["acao", "argumentos"],
    }


def ferramentas_nativas() -> list[dict[str, Any]]:
    """Variante C: o campo `tools` da API do Ollama."""
    saida = []
    for modelo, descricao in ACOES.items():
        campos = _campos(modelo)
        nome = modelo.model_fields["acao"].annotation.__args__[0]  # type: ignore[union-attr]
        saida.append(
            {
                "type": "function",
                "function": {
                    "name": nome,
                    "description": descricao,
                    "parameters": {
                        "type": "object",
                        "properties": campos,
                        "required": list(campos),
                    },
                },
            }
        )
    return saida


def catalogo_em_texto() -> str:
    linhas = []
    for modelo, descricao in ACOES.items():
        nome = modelo.model_fields["acao"].annotation.__args__[0]  # type: ignore[union-attr]
        args = ", ".join(_campos(modelo)) or "nenhum"
        linhas.append(f"- {nome} (argumentos: {args}): {descricao}")
    return "\n".join(linhas)
