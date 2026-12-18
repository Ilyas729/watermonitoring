"""Проверка JWT (RS256) и FastAPI-зависимости аутентификации.

Публичные ключи читаются из таблицы auth.keys (общая БД; запись выполняет
только сервис auth при первичной инициализации). Внешние потребители
получают JWKS по HTTP: GET /api/v1/auth/jwks. Кэш ключей — 5 минут.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

import jwt
from fastapi import Header, Request
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from common.errors import ApiError

ISSUER = "gidromonitor/auth"


@dataclass
class Principal:
    """Распознанный вызов: пользователь, организация, роль, признак оператора."""

    user_id: str | None
    org_id: str | None
    role: str | None
    is_operator: bool
    claims: dict


def make_db_key_provider(session_factory: sessionmaker) -> Callable[[str], str]:
    """Провайдер kid -> public_pem с кэшем (TTL 300 с)."""
    cache: dict[str, tuple[str, float]] = {}

    def provider(kid: str) -> str:
        hit = cache.get(kid)
        if hit and time.time() - hit[1] < 300:
            return hit[0]
        with session_factory() as session:
            row = session.execute(
                text("SELECT public_pem FROM auth.keys WHERE kid = :kid AND active"),
                {"kid": kid},
            ).first()
        if not row:
            raise ApiError(401, "unknown_kid", "Токен подписан неизвестным ключом")
        pem = row[0].strip()
        cache[kid] = (pem, time.time())
        return pem

    return provider


def decode_token(
    token: str, key_provider: Callable[[str], str], expected_typ: str = "access"
) -> dict:
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise ApiError(401, "invalid_token", "Некорректный токен")
    kid = header.get("kid") or ""
    try:
        claims = jwt.decode(
            token,
            key_provider(kid),
            algorithms=["RS256"],
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "iss"]},
        )
    except jwt.ExpiredSignatureError:
        raise ApiError(401, "token_expired", "Срок действия токена истёк")
    except jwt.PyJWTError:
        raise ApiError(401, "invalid_token", "Некорректный токен")
    if claims.get("typ") != expected_typ:
        raise ApiError(401, "wrong_token_type", "Недопустимый тип токена")
    return claims


def require_auth(
    key_provider: Callable[[str], str],
    *,
    need_org: bool = True,
    roles: tuple[str, ...] | None = None,
    operator_only: bool = False,
) -> Callable[[str], Principal]:
    """Фабрика зависимости: Bearer-токен -> Principal с проверками контекста."""

    def dependency(authorization: str = Header(default="")) -> Principal:
        if not authorization.startswith("Bearer "):
            raise ApiError(401, "unauthorized", "Требуется заголовок Authorization: Bearer <token>")
        claims = decode_token(authorization[7:], key_provider)
        principal = Principal(
            user_id=str(claims["sub"]),
            org_id=claims.get("org"),
            role=claims.get("role"),
            is_operator=bool(claims.get("oper", False)),
            claims=claims,
        )
        if need_org and not principal.org_id:
            raise ApiError(403, "no_org_context", "Токен не привязан к организации")
        if roles is not None and principal.role not in roles:
            raise ApiError(403, "forbidden", "Недостаточно прав в организации")
        if operator_only and not principal.is_operator:
            raise ApiError(403, "operator_only", "Раздел доступен только операторам платформы")
        return principal

    return dependency


def make_principal_dep(
    *,
    need_org: bool = True,
    roles: tuple[str, ...] | None = None,
    operator_only: bool = False,
):
    """FastAPI-зависимость, берущая key_provider из app.state текущего сервиса."""

    def dep(request: Request, authorization: str = Header(default="")) -> Principal:
        verifier = require_auth(
            request.app.state.key_provider,
            need_org=need_org,
            roles=roles,
            operator_only=operator_only,
        )
        return verifier(authorization=authorization)

    return dep
