"""Подпись JWT (RS256), генерация RSA-ключей, JWKS и refresh-токены."""
from __future__ import annotations

import base64
import hashlib
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

ISSUER = "gidromonitor/auth"


def generate_keypair() -> tuple[str, str, str]:
    """Новая пара ключей: (kid, private_pem, public_pem)."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    kid = hashlib.sha256(public_pem.encode()).hexdigest()[:16]
    return kid, private_pem, public_pem


def get_active_key(session_factory: sessionmaker) -> tuple[str, str]:
    """(kid, private_pem) активного ключа; при отсутствии создаёт и сохраняет."""
    with session_factory() as session:
        row = session.execute(
            text("SELECT kid, private_pem FROM auth.keys WHERE active ORDER BY created_at DESC LIMIT 1")
        ).first()
        if row:
            return row[0], row[1]
        kid, private_pem, public_pem = generate_keypair()
        session.execute(
            text(
                "INSERT INTO auth.keys (kid, public_pem, private_pem, active) "
                "VALUES (:kid, :pub, :pr, true)"
            ),
            {"kid": kid, "pub": public_pem, "pr": private_pem},
        )
        session.commit()
        return kid, private_pem


def sign_access(
    key_provider: Callable[[], tuple[str, str]],
    *,
    user_id: str,
    org_id: str | None,
    role: str | None,
    is_operator: bool,
    ttl_min: int,
    email: str | None = None,
) -> str:
    kid, private_pem = key_provider()
    now = datetime.now(UTC)
    claims = {
        "iss": ISSUER,
        "sub": user_id,
        "org": org_id,
        "role": role,
        "oper": bool(is_operator),
        "typ": "access",
        "iat": now,
        "exp": now + timedelta(minutes=ttl_min),
    }
    if email:
        claims["email"] = email
    return jwt.encode(claims, private_pem, algorithm="RS256", headers={"kid": kid})


def sign_stream_ticket(
    key_provider: Callable[[], tuple[str, str]],
    *,
    user_id: str,
    org_id: str,
    station_id: str,
    codes: list[str] | None = None,
    ttl_sec: int = 60,
) -> str:
    kid, private_pem = key_provider()
    now = datetime.now(UTC)
    claims = {
        "iss": ISSUER,
        "sub": user_id,
        "org": org_id,
        "st": station_id,
        "codes": (codes or [])[:10],
        "typ": "stream",
        "iat": now,
        "exp": now + timedelta(seconds=ttl_sec),
    }
    return jwt.encode(claims, private_pem, algorithm="RS256", headers={"kid": kid})


def jwk_from_pem(kid: str, public_pem: str) -> dict:
    """JWK (RFC 7517) из открытого ключа PEM."""
    key = serialization.load_pem_public_key(public_pem.strip().encode())
    numbers = key.public_numbers()

    def b64u(value: int) -> str:
        raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return {
        "kty": "RSA",
        "use": "sig",
        "alg": "RS256",
        "kid": kid,
        "n": b64u(numbers.n),
        "e": b64u(numbers.e),
    }


def new_refresh_token() -> tuple[str, str]:
    """(refresh-токен для клиента, sha256-хэш для хранения)."""
    token = secrets.token_urlsafe(48)
    return token, hashlib.sha256(token.encode()).hexdigest()


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def session_org(session: Session, refresh_hash: str) -> str | None:
    row = session.execute(
        text("SELECT org_id FROM auth.sessions WHERE refresh_hash = :h"), {"h": refresh_hash}
    ).first()
    return row[0] if row else None
