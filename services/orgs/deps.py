"""Зависимости сервиса orgs: сессия БД и роли."""
from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy.orm import Session

from common.auth import Principal, make_principal_dep
from common.database import set_rls


def get_session(request: Request) -> Iterator[Session]:
    """Сессия на запрос: commit при успехе, rollback при ошибке."""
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
    """Включает RLS-контекст текущей организации (из JWT, не из запроса клиента)."""
    set_rls(session, **{"app.org_id": principal.org_id})


# Роли в организации (BASELINE §7): owner (владелец), operator (управляет
# станциями/ключами/отчётами), viewer (только чтение). Платформенный оператор
# distinguished признаком is_operator в JWT (не состоит в организациях).
require_member = make_principal_dep()
require_operator = make_principal_dep(roles=("owner", "operator"))
require_owner = make_principal_dep(roles=("owner",))
require_any_user = make_principal_dep(need_org=False)
require_platform_operator = make_principal_dep(need_org=False, operator_only=True)
