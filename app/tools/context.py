import uuid
from dataclasses import dataclass

from app.domain.access import Actor
from app.domain.enums import ActorType
from app.domain.knowledge import QueryEmbedding

AGENT_ACTOR = Actor(ActorType.AGENT, "agente")


@dataclass(frozen=True, slots=True)
class RunContext:
    """Sobre qual caso o agente está trabalhando. Quem monta é o backend, a partir da linha
    gravada da solicitação. Nenhum campo vem da saída do modelo, e é por isso que os contratos
    das ferramentas não têm nenhum campo de cliente: o modelo não tem onde escolhê-lo."""

    customer_id: uuid.UUID
    request_id: uuid.UUID
    run_id: uuid.UUID
    # A mensagem original do cliente. A política a usa para saber o que ele de fato pediu.
    message: str
    # O vetor da mensagem, calculado antes de abrir a transação. Só a busca na base usa.
    query_embedding: QueryEmbedding | None = None
