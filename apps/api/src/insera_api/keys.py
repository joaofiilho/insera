"""API keys: formato, geração e verificação.

Formato: ``ins_<prefixo>.<segredo>``. O prefixo é público, indexado e único;
serve para achar a linha sem varrer a tabela. O segredo (256 bits) só existe no
momento da criação; o banco guarda o hash argon2id (RFC 9106, perfil de baixa
memória: t=3, m=64 MiB, p=1).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_HASHER = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=1)
_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"  # sem caracteres ambíguos


@dataclass(frozen=True, slots=True)
class NewApiKey:
    key: str
    """Valor completo, mostrado uma única vez."""
    prefix: str
    key_hash: str


def generate_api_key() -> NewApiKey:
    prefix = "ins_" + "".join(secrets.choice(_ALPHABET) for _ in range(12))
    secret = secrets.token_urlsafe(32)
    return NewApiKey(f"{prefix}.{secret}", prefix, _HASHER.hash(secret))


def split_api_key(key: str) -> tuple[str, str] | None:
    prefix, sep, secret = key.partition(".")
    if not sep or not prefix.startswith("ins_") or not secret or len(key) > 200:
        return None
    return prefix, secret


def verify_secret(key_hash: str, secret: str) -> bool:
    try:
        return _HASHER.verify(key_hash, secret)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
