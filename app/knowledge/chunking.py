"""Como um documento da base vira trechos. Regra pura: sem banco, sem rede e sem modelo.

Cada seção `##` é um trecho, porque foi escrita para responder a uma pergunta. Cortar por número de
caracteres separaria a regra da exceção dela, e o modelo poderia ler só uma das duas. Seção longa
quebra entre parágrafos. Documento fora do formato é erro: a base é nossa, e recusar é melhor que
perder texto em silêncio.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from app.domain.knowledge import MAX_CHUNK_CHARS
from app.domain.text import normalize_text

_SECTION = re.compile(r"^##[ \t]+(.+?)[ \t]*$", re.MULTILINE)
_PARAGRAPHS = re.compile(r"\n\s*\n")


class InvalidDocument(ValueError):
    """Documento fora do formato. A mensagem é nossa e vai para quem está rodando a ingestão."""


@dataclass(frozen=True, slots=True)
class Chunk:
    source: str
    title: str
    content: str

    @property
    def text_for_embedding(self) -> str:
        # Com o título: "Multa e juros por atraso" diz do que o parágrafo trata.
        return f"{self.title}\n{self.content}"


def _slug(heading: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", normalize_text(heading)).strip("-")


def _pieces(name: str, body: str) -> list[str]:
    pieces: list[str] = []
    current = ""
    for paragraph in _PARAGRAPHS.split(body.strip()):
        # A quebra de linha do arquivo é só para caber na tela: não faz parte do parágrafo.
        joined = " ".join(paragraph.split())
        if len(joined) > MAX_CHUNK_CHARS:
            raise InvalidDocument(
                f"{name}: há um parágrafo com mais de {MAX_CHUNK_CHARS} caracteres"
            )
        candidate = f"{current}\n\n{joined}" if current else joined
        if len(candidate) > MAX_CHUNK_CHARS:
            pieces.append(current)
            current = joined
        else:
            current = candidate
    pieces.append(current)
    return pieces


def split_document(name: str, markdown: str) -> list[Chunk]:
    first_line, _, rest = markdown.replace("\r\n", "\n").strip().partition("\n")
    if not first_line.startswith("# "):
        raise InvalidDocument(f"{name}: o documento precisa começar com um título `# `")
    document_title = first_line.removeprefix("# ").strip()

    before_first_section, *sections = _SECTION.split(rest)
    if before_first_section.strip():
        raise InvalidDocument(f"{name}: há texto fora de uma seção `## `")
    if not sections:
        raise InvalidDocument(f"{name}: o documento não tem nenhuma seção `## `")

    chunks: list[Chunk] = []
    seen: set[str] = set()
    for heading, body in zip(sections[::2], sections[1::2], strict=True):
        if not body.strip():
            raise InvalidDocument(f"{name}: a seção `{heading}` está vazia")
        slug = _slug(heading)
        if slug in seen:
            raise InvalidDocument(f"{name}: a seção `{heading}` está repetida")
        seen.add(slug)
        for number, piece in enumerate(_pieces(name, body), start=1):
            suffix = "" if number == 1 else f"-{number}"
            chunks.append(
                Chunk(
                    source=f"{name}#{slug}{suffix}",
                    title=f"{document_title}: {heading}",
                    content=piece,
                )
            )
    return chunks


def load_chunks(folder: Path) -> list[Chunk]:
    paths = sorted(folder.glob("*.md"))
    if not paths:
        raise InvalidDocument(f"nenhum documento em {folder}")
    return [
        chunk
        for path in paths
        for chunk in split_document(path.stem, path.read_text(encoding="utf-8"))
    ]
