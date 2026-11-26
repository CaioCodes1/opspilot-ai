# syntax=docker/dockerfile:1.7
# ---------------------------------------------------------------------------
# - Dependências de requirements.lock com --require-hashes: o build falha se um
#   pacote baixado não tiver exatamente o hash travado.
# - O pacote não é "instalado"; o código entra por COPY e PYTHONPATH.
# - pip removido: o scanner lê as bibliotecas embutidas nele como se fossem do
#   projeto, e um instalador à mão facilita a vida de quem invadir o contêiner.
# - psycopg[binary] já traz a libpq: nenhum compilador, nenhum pacote extra.
# ---------------------------------------------------------------------------

FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY requirements.lock /tmp/requirements.lock
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --require-hashes --no-deps -r /tmp/requirements.lock \
    && /opt/venv/bin/pip uninstall -y pip \
    && rm -f /opt/venv/bin/pip*

# ---------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/srv/opspilot

# A imagem base costuma chegar com CVE do Debian já corrigida e ainda não aplicada.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

RUN /usr/local/bin/python -m pip uninstall -y pip setuptools wheel 2>/dev/null || true \
    && rm -rf /usr/local/lib/python3.12/site-packages/pip \
              /usr/local/lib/python3.12/site-packages/pip-*.dist-info \
              /usr/local/bin/pip*

RUN groupadd --gid 10001 opspilot \
    && useradd --uid 10001 --gid opspilot --no-create-home --shell /usr/sbin/nologin opspilot

WORKDIR /srv/opspilot
COPY --from=builder /opt/venv /opt/venv
COPY --chown=opspilot:opspilot alembic.ini ./
COPY --chown=opspilot:opspilot alembic ./alembic
COPY --chown=opspilot:opspilot app ./app
# A base de conhecimento entra para a ingestão rodar no serviço `migrate`, o único com a credencial
# de dono. Fica do root: o usuário do contêiner lê, mas não altera o texto que o agente vai citar.
COPY base_de_conhecimento ./base_de_conhecimento

USER opspilot
EXPOSE 8000

# /health/live não toca no banco: uma queda do PostgreSQL não deve fazer o
# orquestrador matar e recriar a API em laço.
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
