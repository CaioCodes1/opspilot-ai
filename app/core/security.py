"""Senhas, tokens e chaves. Só criptografia: nada aqui toca no banco nem conhece HTTP."""

import hashlib
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

from app.core.config import Settings

# Parâmetros padrão da biblioteca (RFC 9106, perfil de pouca memória): 64 MiB por verificação.
_hasher = PasswordHasher()
# Quem pede um e-mail inexistente gasta o mesmo tempo de quem erra a senha: sem isto, o
# tempo de resposta diria quais e-mails têm conta.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(32))
# Quantas verificações rodam ao mesmo tempo, por processo. Cada uma reserva 64 MiB: sem teto, uma
# rajada de logins esgota a memória da máquina antes de qualquer limite por conta fazer efeito.
MAX_CONCURRENT_PASSWORD_CHECKS = 2
PASSWORD_CHECK_WAIT_SECONDS = 10
_password_checks = threading.BoundedSemaphore(MAX_CONCURRENT_PASSWORD_CHECKS)

JWT_ALGORITHM = "HS256"
_JWT_ISSUER = "opspilot"
_JWT_AUDIENCE = "opspilot-api"
# Um token nosso cabe com folga. O limite evita decodificar um cabeçalho gigante.
_MAX_TOKEN_LENGTH = 2048
_USER_CODE = re.compile(r"USU-[0-9]{1,18}")

_API_KEY_PREFIX = "opk_"
_API_KEY = re.compile(_API_KEY_PREFIX + r"[A-Za-z0-9_-]{43}")
_API_KEY_VISIBLE_LENGTH = 12


def hash_password(password: str) -> str:
    return _hasher.hash(password)


class PasswordCheckBusyError(Exception):
    """Verificações demais na fila. Quem chama responde 503: não é erro de senha."""


def verify_password(stored_hash: str | None, password: str) -> bool:
    """`None` é o usuário que não existe: a verificação roda do mesmo jeito e dá `False`."""
    if not _password_checks.acquire(timeout=PASSWORD_CHECK_WAIT_SECONDS):
        raise PasswordCheckBusyError
    try:
        verified = _hasher.verify(stored_hash or _DUMMY_HASH, password)
    except (Argon2Error, InvalidHashError):
        return False
    finally:
        _password_checks.release()
    return verified and stored_hash is not None


def issue_access_token(user_code: str, settings: Settings, *, now: datetime | None = None) -> str:
    """O token só diz quem é. O papel fica de fora de propósito: é lido do banco a cada
    requisição, e um token antigo não mantém um papel que a pessoa já perdeu."""
    issued_at = now or datetime.now(UTC)
    return jwt.encode(
        {
            "sub": user_code,
            "iss": _JWT_ISSUER,
            "aud": _JWT_AUDIENCE,
            "iat": issued_at,
            "exp": issued_at + timedelta(minutes=settings.access_token_minutes),
        },
        settings.jwt_secret.get_secret_value(),
        algorithm=JWT_ALGORITHM,
    )


def decode_access_token(token: str, settings: Settings) -> str | None:
    """Devolve o código do usuário, ou `None` para qualquer token que não seja válido."""
    if len(token) > _MAX_TOKEN_LENGTH:
        return None
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            # Fixado: o algoritmo nunca é escolhido pelo cabeçalho do token, senão "none" passa.
            algorithms=[JWT_ALGORITHM],
            audience=_JWT_AUDIENCE,
            issuer=_JWT_ISSUER,
            options={"require": ["sub", "iss", "aud", "iat", "exp"]},
        )
    except jwt.InvalidTokenError:
        return None
    subject = claims["sub"]
    return subject if _USER_CODE.fullmatch(subject) else None


@dataclass(frozen=True, slots=True)
class GeneratedApiKey:
    raw: str
    hash: str
    prefix: str


def _digest(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def generate_api_key() -> GeneratedApiKey:
    """A chave em claro só existe no retorno desta função, e é mostrada uma única vez."""
    raw = _API_KEY_PREFIX + secrets.token_urlsafe(32)
    return GeneratedApiKey(raw=raw, hash=_digest(raw), prefix=raw[:_API_KEY_VISIBLE_LENGTH])


def hash_api_key(raw: str) -> str | None:
    """SHA-256, não Argon2: a chave tem 256 bits aleatórios, então não há dicionário para
    atacar, e 64 MiB a cada chamada do n8n custariam caro à toa. A senha é o caso oposto.

    Fora do formato devolve `None`, e a busca nem chega ao banco.
    """
    return _digest(raw) if _API_KEY.fullmatch(raw) else None
