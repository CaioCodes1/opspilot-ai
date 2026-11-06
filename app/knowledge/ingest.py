"""Carrega a pasta `base_de_conhecimento/` no banco. Rodar de novo substitui tudo.

    python -m app.knowledge.ingest

Roda com a credencial de migração, porque a aplicação só pode ler a tabela. Quem controla o que o
agente lê é quem controla estes arquivos: um documento adulterado já fez o modelo mentir no spike.

Os vetores são calculados antes de abrir a transação (invariante 4), e a troca é uma transação só:
quem busca durante a ingestão vê a base antiga inteira ou a nova inteira, nunca metade de cada.
"""

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, delete, insert

from app.core.config import LLMSettings, MigrationSettings
from app.db.models import KnowledgeChunk
from app.knowledge.chunking import Chunk, load_chunks
from app.llm.ollama import OllamaProvider
from app.llm.port import LLMProvider
from app.llm.structured import DEFAULT_MAX_ATTEMPTS, embed_with_retries

DEFAULT_FOLDER = Path("base_de_conhecimento")
_BATCH_SIZE = 16


def ingest(
    engine: Engine,
    provider: LLMProvider,
    chunks: Sequence[Chunk],
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> int:
    if not chunks:
        # Apagaria a base inteira, e o agente passaria a recusar tudo sem nenhum erro aparente.
        raise ValueError("não há trechos para carregar")
    rows: list[dict[str, Any]] = []
    for start in range(0, len(chunks), _BATCH_SIZE):
        batch = chunks[start : start + _BATCH_SIZE]
        embeddings = embed_with_retries(
            provider, [chunk.text_for_embedding for chunk in batch], max_attempts=max_attempts
        )
        rows.extend(
            {
                "source": chunk.source,
                "title": chunk.title,
                "content": chunk.content,
                "embedding": list(vector),
                "embedding_model": embeddings.model,
            }
            for chunk, vector in zip(batch, embeddings.vectors, strict=True)
        )
    with engine.begin() as connection:
        connection.execute(delete(KnowledgeChunk))
        connection.execute(insert(KnowledgeChunk), rows)
    return len(rows)


def main() -> None:  # pragma: no cover
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pasta", type=Path, default=DEFAULT_FOLDER)
    args = parser.parse_args()
    settings = MigrationSettings()
    engine = create_engine(settings.migration_database_url.get_secret_value())
    try:
        with OllamaProvider.from_settings(LLMSettings()) as provider:
            print("trechos carregados:", ingest(engine, provider, load_chunks(args.pasta)))
    finally:
        engine.dispose()


if __name__ == "__main__":  # pragma: no cover
    main()
