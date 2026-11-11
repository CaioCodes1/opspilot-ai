#!/usr/bin/env sh
# Roda localmente as mesmas verificações do CI. Uso: sh scripts/verificar.sh
# Precisa do banco de testes: docker-compose --profile test up -d db-test
set -eu
PY="${PYTHON:-.venv/bin/python}"
[ -x "$PY" ] || PY=".venv/Scripts/python.exe"

# Sem banco, os testes de integração falham em vez de serem pulados.
export OPSPILOT_REQUIRE_DB=1
export TEST_DATABASE_URL="${TEST_DATABASE_URL:-postgresql+psycopg://opspilot:opspilot@127.0.0.1:5436/opspilot_test}"

step() { printf '\n==> %s\n' "$1"; }

step "Ruff (lint + regras de segurança)"; "$PY" -m ruff check .
step "Ruff (formato)"; "$PY" -m ruff format --check .
step "mypy (estrito)"; "$PY" -m mypy app dashboard
step "Testes + cobertura"; "$PY" -m pytest -q --cov --cov-report=term
step "Deriva entre modelos e migrações"
OPSPILOT_MIGRATION_DATABASE_URL="$TEST_DATABASE_URL" "$PY" -m alembic check
step "Dependências vulneráveis"
"$PY" -m pip_audit --require-hashes --disable-pip -r requirements.lock
"$PY" -m pip_audit --require-hashes --disable-pip -r requirements-dashboard.lock
printf '\nTudo verde.\n'
