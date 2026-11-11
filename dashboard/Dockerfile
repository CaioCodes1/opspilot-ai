# syntax=docker/dockerfile:1.7
# ---------------------------------------------------------------------------
# O dashboard numa imagem própria: só o Streamlit e o pacote `dashboard/`.
# Não leva o código da API nem acesso ao banco; fala com a API por HTTP.
# Mesmas regras da imagem da API: lock com hash, sem pip, usuário sem login.
# ---------------------------------------------------------------------------

FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY requirements-dashboard.lock /tmp/requirements.lock
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --require-hashes --no-deps -r /tmp/requirements.lock \
    && /opt/venv/bin/pip uninstall -y pip \
    && rm -f /opt/venv/bin/pip*

# ---------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/srv/opspilot \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    STREAMLIT_SERVER_HEADLESS=true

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
COPY --chown=opspilot:opspilot dashboard ./dashboard

USER opspilot
EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=2).status == 200 else 1)"]

CMD ["streamlit", "run", "dashboard/app.py", "--server.address", "0.0.0.0", "--server.port", "8501"]
