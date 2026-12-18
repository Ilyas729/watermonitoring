"""Зависимости сервиса reports."""
from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Header, Request
from sqlalchemy.orm import Session

from common.auth import make_principal_dep
from common.database import set_rls

require_member = make_principal_dep()
# Создание отчётов — owner/operator (B7: viewer получает 403).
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


def org_context(session: Session, principal) -> None:
    set_rls(session, **{"app.org_id": principal.org_id})


def internal_org_context(
    request: Request,
    x_internal_token: Annotated[str, Header()] = "",
    x_org_id: Annotated[str, Header()] = "",
) -> str:
    """Внутренние вызовы сервисов: X-Internal-Token + X-Org-Id (контекст RLS)."""
    from common.errors import ApiError

    if x_internal_token != request.app.state.settings.internal_token:
        raise ApiError(401, "bad_internal_token", "Неверный внутренний токен сервиса")
    return x_org_id
