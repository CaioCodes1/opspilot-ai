"""Como um texto de fora entra no prompt."""


def wrap_untrusted(tag: str, text: str) -> str:
    """Coloca o texto entre marcadores, sem deixar que ele os feche.

    Sem o escape, um cliente que escrevesse `</mensagem_do_cliente>` sairia do bloco de dados e o
    que viesse depois pareceria parte do prompt. Isso dificulta a manipulação, mas não a resolve: o
    modelo ainda pode obedecer ao texto. Quem contém o estrago é o backend, não esta função.
    """
    escaped = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"<{tag}>{escaped}</{tag}>"
