import unicodedata


def normalize_text(text: str) -> str:
    """Sem acento, sem maiúscula e com um espaço só: a forma em que as regras comparam texto."""
    without_accents = "".join(
        character
        for character in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(character)
    )
    return " ".join(without_accents.casefold().split())
