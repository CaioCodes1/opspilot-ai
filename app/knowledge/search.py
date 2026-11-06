"""A busca: a mensagem do cliente vira um vetor, e o banco devolve os trechos mais parecidos.

São dois passos separados por causa do invariante 4. `embed_query` chama o modelo, e por isso roda
antes de qualquer transação. `search_chunks` só lê o banco, e por isso roda dentro de uma.

Abaixo de `MIN_SIMILARITY`, a busca não devolve nada. É dela que nasce a recusa por falta de
evidência: sem trechos, a gramática não oferece `resolvido`, e o caso vai para uma pessoa.
"""

from dataclasses import dataclass

from sqlalchemy import Connection, Float, select

from app.db.models import KnowledgeChunk
from app.domain.knowledge import MAX_QUERY_CHARS, MIN_SIMILARITY, TOP_K, QueryEmbedding
from app.llm.port import LLMProvider
from app.llm.structured import DEFAULT_MAX_ATTEMPTS, embed_with_retries


@dataclass(frozen=True, slots=True)
class FoundChunk:
    source: str
    title: str
    content: str
    similarity: float


def embed_query(
    provider: LLMProvider, message: str, *, max_attempts: int = DEFAULT_MAX_ATTEMPTS
) -> QueryEmbedding:
    embeddings = embed_with_retries(
        provider, [message[:MAX_QUERY_CHARS]], max_attempts=max_attempts
    )
    return QueryEmbedding(vector=embeddings.vectors[0], model=embeddings.model)


def search_chunks(
    connection: Connection,
    query: QueryEmbedding,
    *,
    limit: int = TOP_K,
    min_similarity: float = MIN_SIMILARITY,
) -> list[FoundChunk]:
    # `<=>` é a distância de cosseno do pgvector: 0 é a mesma direção, e 2 é a direção oposta.
    distance = KnowledgeChunk.embedding.op("<=>", return_type=Float())(list(query.vector))
    rows = connection.execute(
        select(
            KnowledgeChunk.source,
            KnowledgeChunk.title,
            KnowledgeChunk.content,
            distance.label("distance"),
        )
        # Vetor de outro modelo não é comparável: o número sairia, e não significaria nada.
        .where(KnowledgeChunk.embedding_model == query.model, distance <= 1 - min_similarity)
        # A fonte desempata, para a mesma busca devolver sempre os mesmos trechos.
        .order_by(distance, KnowledgeChunk.source)
        .limit(limit)
    ).all()
    return [FoundChunk(r.source, r.title, r.content, 1 - r.distance) for r in rows]
