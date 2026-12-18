"""Зависимости сервиса телеметрии: сессия, RLS-контекст, JWT/API-ключ, внутренние вызовы."""
from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Header, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.auth import Principal, make_principal_dep
from common.database import set_rls
from common.errors import ApiError
from services.orgs.security import sha256_hex

require_member = make_principal_dep()

# Управление правилами, квитирование и коррекция — роль operator и выше
# (BASELINE §8: «не ниже operator»; инвариант §19.5).
require_operator = make_principal_dep(roles=("owner", "operator"))


def get_session(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def org_context(session: Session, principal: Principal) -> None:
    """RLS-контекст организации из JWT (не из параметров запроса)."""
    set_rls(session, **{"app.org_id": principal.org_id})


def read_principal_or_api_key(
    request: Request,
    authorization: str = Header(default=""),
    x_api_key: str = Header(default=""),
) -> Principal:
    """Чтение данных: Bearer JWT члена организации ИЛИ X-Api-Key внешней системы.

    API-ключ даёт контекст организации с ролью viewer (только чтение)
    — сценарий «внешняя система-потребитель данных» из НИР.
    """
    if authorization.startswith("Bearer "):
        from common.auth import require_auth

        return require_auth(request.app.state.key_provider)(authorization=authorization)
    if x_api_key:
        factory = request.app.state.session_factory
        with factory() as session:
            org_id = session.execute(
                text("SELECT orgs.api_key_org(:h)"), {"h": sha256_hex(x_api_key)}
            ).scalar()
        if not org_id:
            raise ApiError(401, "bad_api_key", "API-ключ недействителен или отозван")
        return Principal(
            user_id=None, org_id=str(org_id), role="viewer", is_operator=False, claims={}
        )
    raise ApiError(401, "unauthorized", "Требуется Authorization: Bearer или X-Api-Key")


def internal_org_context(
    request: Request,
    x_internal_token: Annotated[str, Header()] = "",
    x_org_id: Annotated[str, Header()] = "",
) -> str:
    """Внутренние вызовы сервисов: X-Internal-Token + X-Org-Id (контекст RLS)."""
    if x_internal_token != request.app.state.settings.internal_token:
        raise ApiError(401, "bad_internal_token", "Неверный внутренний токен сервиса")
    return x_org_id
