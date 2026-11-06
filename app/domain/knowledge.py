"""Os parâmetros da busca na base de conhecimento. Regra pura: sem banco, sem rede e sem modelo."""

from dataclasses import dataclass

# O tamanho do vetor do `bge-m3`. Outro modelo exige outra migração, não só outra configuração.
EMBEDDING_DIMENSIONS = 1024
# Quantos trechos o modelo recebe. Com trechos de até 800 caracteres, cabem no contexto dele.
TOP_K = 3
MAX_CHUNK_CHARS = 800
# A busca é pela mensagem do cliente, e uma mensagem longa cabe no modelo de chat, mas não precisa
# inteira na busca. Com até 4 bytes por caractere, este limite sempre cabe no contexto da busca.
MAX_QUERY_CHARS = 1000
# Abaixo disto, a busca responde que não achou nada. Calibrado no conjunto de desenvolvimento:
# ver `docs/conhecimento.md`, que traz o que se ganha e o que se perde com este valor.
MIN_SIMILARITY = 0.5

KNOWLEDGE_TOOL = "consultar_base_de_conhecimento"


@dataclass(frozen=True, slots=True)
class QueryEmbedding:
    """O vetor da busca e o modelo que o gerou. Só faz sentido comparar vetores do mesmo modelo."""

    vector: tuple[float, ...]
    model: str
