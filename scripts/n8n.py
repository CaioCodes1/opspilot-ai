"""Liga um n8n só deste projeto, com os cinco fluxos de `n8n/`.

    python scripts/n8n.py            n8n contra a pilha local (API na 8002), até o Ctrl+C
    python scripts/n8n.py --testes   tudo descartável: banco de testes, API na 8003, n8n numa pasta
                                     temporária; roda tests/n8n e desliga

Os fluxos são importados e publicados pela linha de comando do n8n, com ele desligado: não precisa
criar conta nem abrir o editor. Precisa de Node 20+ (o n8n vem pelo npx) e do Mailpit:

    docker-compose --profile n8n up -d mailpit

No modo normal, a chave de serviço vem de `OPSPILOT_N8N_API_KEY`, no ambiente ou no `.env`. Crie
uma com `docker-compose run --rm migrate python -m app.db.service_key`.
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

FLUXOS = RAIZ / "n8n"
N8N = "n8n@2.43.5"
IDS = (
    "opspilotEntrada1",
    "opspilotConsulta",
    "opspilotDesfecho",
    "opspilotAprovaca",
    "opspilotFalhas01",
)
PORTA_N8N = 5678
WEBHOOK = f"http://127.0.0.1:{PORTA_N8N}/webhook/opspilot/entrada"
MAILPIT = "http://127.0.0.1:8025"
API_DA_PILHA = "http://127.0.0.1:8002"
PORTA_API_DE_TESTE = 8003
LOGS = RAIZ / "logs"
# O n8n leva minutos para registrar os webhooks depois de dizer que subiu.
ESPERA_MAXIMA = 600


def _npx() -> str:
    caminho = shutil.which("npx")
    if not caminho:
        sys.exit("Não achei o npx. Instale o Node.js 20 ou mais novo.")
    return caminho


def _ler_env() -> dict[str, str]:
    arquivo = RAIZ / ".env"
    if not arquivo.exists():
        return {}
    pares = (
        linha.split("=", 1)
        for linha in arquivo.read_text(encoding="utf-8").splitlines()
        if "=" in linha and not linha.lstrip().startswith("#")
    )
    return {chave.strip(): valor.strip() for chave, valor in pares}


def _porta_ocupada(porta: int) -> bool:
    with socket.socket() as conexao:
        return conexao.connect_ex(("127.0.0.1", porta)) == 0


def _get(url: str) -> tuple[int, str]:
    try:
        # nosemgrep: dynamic-urllib-use-detected - só endereços fixos de 127.0.0.1
        with urllib.request.urlopen(url, timeout=3) as resposta:  # noqa: S310 - só localhost
            return resposta.status, resposta.read().decode()
    except urllib.error.HTTPError as erro:
        return erro.code, erro.read().decode()
    except (urllib.error.URLError, OSError):
        # Ainda não está escutando a porta.
        return 0, ""


def _ambiente_n8n(pasta: Path, api: str, chave: str) -> dict[str, str]:
    return {
        **os.environ,
        "N8N_USER_FOLDER": str(pasta),
        "N8N_LISTEN_ADDRESS": "127.0.0.1",
        "N8N_PORT": str(PORTA_N8N),
        "N8N_DIAGNOSTICS_ENABLED": "false",
        "N8N_PERSONALIZATION_ENABLED": "false",
        "N8N_VERSION_NOTIFICATIONS_ENABLED": "false",
        # Os fluxos leem endereço e chave do ambiente, e por isso nada disso fica nos arquivos.
        # O custo: qualquer fluxo desta instância lê qualquer variável dela. Por isso o n8n
        # roda com uma pasta e um processo só deste projeto.
        "N8N_BLOCK_ENV_ACCESS_IN_NODE": "false",
        "OPSPILOT_API_URL": api,
        "OPSPILOT_API_KEY": chave,
        "OPSPILOT_MAILPIT_URL": MAILPIT,
    }


def _importar(ambiente: Mapping[str, str]) -> None:
    print("Importando e publicando os fluxos (o n8n precisa estar desligado)...")
    comandos = [["import:workflow", "--separate", f"--input={FLUXOS}"]]
    comandos += [["publish:workflow", f"--id={id_}"] for id_ in IDS]
    for argumentos in comandos:
        subprocess.run(  # noqa: S603 - comando fixo, sem entrada de usuário
            [_npx(), "--yes", N8N, *argumentos],
            env=dict(ambiente),
            check=True,
            stdout=subprocess.DEVNULL,
        )


def _ligar(comando: list[str], log: Path, ambiente: Mapping[str, str]) -> subprocess.Popen[bytes]:
    LOGS.mkdir(exist_ok=True)
    extra: dict[str, int] = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
    )
    return subprocess.Popen(  # noqa: S603 - comando fixo
        comando,
        cwd=RAIZ,
        env=dict(ambiente),
        stdout=log.open("w", encoding="utf-8"),
        stderr=subprocess.STDOUT,
        **extra,  # type: ignore[call-overload]
    )


def _desligar(processo: subprocess.Popen[bytes]) -> None:
    if processo.poll() is not None:
        return
    if os.name == "nt":
        # O npx abre o node como filho: sem /T, o n8n continuaria rodando sozinho.
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        # nosemgrep: dangerous-subprocess-use-tainted-env-args - script de desenvolvimento, que já
        # confia no ambiente de quem o roda
        subprocess.run(  # noqa: S603 - comando fixo do Windows
            [str(taskkill), "/PID", str(processo.pid), "/T", "/F"], capture_output=True, check=False
        )
    else:
        processo.terminate()
    processo.wait(timeout=30)


def _esperar(processos: list[subprocess.Popen[bytes]], api: str) -> None:
    inicio = time.monotonic()
    while True:
        if any(processo.poll() is not None for processo in processos):
            sys.exit(f"Um dos processos parou. Veja os logs em {LOGS}.")
        api_ok = _get(f"{api}/health/live")[0] == 200
        status, corpo = _get(WEBHOOK)
        # Registrado, o webhook de POST responde ao GET dizendo que só aceita POST.
        registrado = status not in (0, 404) or (status == 404 and "POST" in corpo)
        if api_ok and registrado:
            print(f"Tudo pronto em {time.monotonic() - inicio:.0f} s.")
            return
        if time.monotonic() - inicio > ESPERA_MAXIMA:
            sys.exit(f"O n8n não registrou os webhooks em {ESPERA_MAXIMA} s. Veja {LOGS}.")
        time.sleep(3)


def _exigir_mailpit() -> None:
    if _get(f"{MAILPIT}/api/v1/info")[0] != 200:
        sys.exit("O Mailpit não respondeu. Suba com: docker-compose --profile n8n up -d mailpit")


def _preparar_banco_de_teste() -> tuple[str, str]:
    """Recria o banco de testes do zero e devolve a URL do papel da aplicação e uma chave nova."""
    from alembic import command
    from sqlalchemy import create_engine, make_url

    from app.db.base import APP_ROLE
    from app.db.migrate import alembic_config
    from app.db.service_key import N8N_SCOPES
    from app.domain.access import SYSTEM_ACTOR
    from app.services.api_keys import create_api_key
    from tests.integration.conftest import APP_PASSWORD, prepare_database

    dono = os.environ.get("TEST_DATABASE_URL")
    if not dono:
        sys.exit("Defina TEST_DATABASE_URL, como no scripts/verificar.sh.")
    command.downgrade(alembic_config(dono), "base")
    prepare_database(dono)
    engine = create_engine(dono)
    try:
        _, chave = create_api_key(
            engine, actor=SYSTEM_ACTOR, name="n8n-ponta-a-ponta", scopes=N8N_SCOPES
        )
    finally:
        engine.dispose()
    aplicacao = make_url(dono).set(username=APP_ROLE, password=APP_PASSWORD)
    return aplicacao.render_as_string(hide_password=False), chave


def testes() -> int:
    for porta in (PORTA_N8N, PORTA_API_DE_TESTE):
        if _porta_ocupada(porta):
            sys.exit(f"A porta {porta} já está em uso.")
    _exigir_mailpit()
    url_da_aplicacao, chave = _preparar_banco_de_teste()
    api = f"http://127.0.0.1:{PORTA_API_DE_TESTE}"
    ambiente_api = {
        **os.environ,
        "OPSPILOT_ENVIRONMENT": "test",
        "OPSPILOT_DATABASE_URL": url_da_aplicacao,
        "OPSPILOT_JWT_SECRET": secrets.token_urlsafe(48),
    }
    with tempfile.TemporaryDirectory(prefix="opspilot-n8n-") as pasta:
        ambiente = _ambiente_n8n(Path(pasta), api, chave)
        _importar(ambiente)
        servidor = _ligar(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(PORTA_API_DE_TESTE),
            ],
            LOGS / "api-de-teste.log",
            ambiente_api,
        )
        n8n = _ligar([_npx(), "--yes", N8N, "start"], LOGS / "n8n.log", ambiente)
        try:
            _esperar([servidor, n8n], api)
            # Caixa vazia: cada execução dos testes começa sem e-mail de outra.
            limpar = urllib.request.Request(  # noqa: S310 - só localhost
                f"{MAILPIT}/api/v1/messages", method="DELETE"
            )
            # nosemgrep: dynamic-urllib-use-detected - endereço fixo do Mailpit local
            urllib.request.urlopen(limpar, timeout=5)  # noqa: S310 - só localhost
            pytest = [
                sys.executable,
                "-m",
                "pytest",
                "-m",
                "n8n",
                "tests/n8n",
                "-p",
                "no:cacheprovider",
            ]
            return subprocess.run(  # noqa: S603 - comando fixo
                pytest,
                cwd=RAIZ,
                env={**os.environ, "OPSPILOT_E2E_API": api, "OPSPILOT_E2E_KEY": chave},
                check=False,
            ).returncode
        finally:
            print("Desligando...")
            _desligar(n8n)
            _desligar(servidor)


def demonstracao() -> int:
    chave = os.environ.get("OPSPILOT_N8N_API_KEY") or _ler_env().get("OPSPILOT_N8N_API_KEY")
    if not chave:
        sys.exit("Defina OPSPILOT_N8N_API_KEY. Crie a chave com: python -m app.db.service_key")
    if _porta_ocupada(PORTA_N8N):
        sys.exit(f"A porta {PORTA_N8N} já está em uso.")
    _exigir_mailpit()
    ambiente = _ambiente_n8n(RAIZ / ".n8n-local", API_DA_PILHA, chave)
    _importar(ambiente)
    n8n = _ligar([_npx(), "--yes", N8N, "start"], LOGS / "n8n.log", ambiente)
    try:
        _esperar([n8n], API_DA_PILHA)
        print(f"Editor: http://127.0.0.1:{PORTA_N8N}   E-mails: {MAILPIT}   Ctrl+C desliga.")
        while n8n.poll() is None:
            time.sleep(1)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        _desligar(n8n)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--testes", action="store_true", help="roda os testes de ponta a ponta")
    return testes() if parser.parse_args().testes else demonstracao()


if __name__ == "__main__":
    sys.exit(main())
