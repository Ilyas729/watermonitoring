"""Пароли (scrypt из стандартной библиотеки), токены приглашений и API-ключей, slug."""
from __future__ import annotations

import base64
import hashlib
import re
import secrets

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P, _SCRYPT_DKLEN = 2**14, 8, 1, 32


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_DKLEN
    )
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, hash_b64 = stored.split("$")
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
    except (ValueError, TypeError):
        return False
    dk = hashlib.scrypt(
        password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_DKLEN
    )
    return secrets.compare_digest(dk, expected)


def password_policy_ok(password: str) -> bool:
    """Минимум 8 символов, буквы и цифры."""
    return (
        len(password) >= 8
        and any(c.isdigit() for c in password)
        and any(c.isalpha() for c in password)
    )


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_invite_token() -> tuple[str, str]:
    """(токен для отправки, sha256-хэш для хранения)."""
    token = secrets.token_urlsafe(32)
    return token, sha256_hex(token)


def new_api_key() -> tuple[str, str, str]:
    """(полный ключ, префикс для списка, sha256-хэш для хранения)."""
    key = "gm_" + secrets.token_urlsafe(36)
    return key, key[:10], sha256_hex(key)


def slugify(name: str) -> str:
    slug = re.sub(r"[^0-9a-zа-яё]+", "-", name.lower()).strip("-")
    return slug[:48] or "org"
