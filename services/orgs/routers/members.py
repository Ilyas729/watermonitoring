"""Управление составом организации."""
from __future__ import annotations

import uuid as uuid_mod

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.errors import ApiError
from services.orgs import audit
from services.orgs.deps import get_session, org_context, require_member, require_owner
from services.orgs.schemas import MemberOut, MemberRoleIn

router = APIRouter(prefix="/api/v1/orgs/members", tags=["Состав"])


def _members(session: Session) -> list[MemberOut]:
    rows = session.execute(
        text(
            "SELECT m.user_id, u.email, u.name, m.role, m.created_at "
            "FROM orgs.memberships m JOIN orgs.users u ON u.id = m.user_id "
            "ORDER BY m.created_at"
        )
    ).mappings().all()
    return [
        MemberOut(
            user_id=r.user_id,
            email=r.email,
            name=r.name,
            role=r.role,
            created_at=r.created_at,
        )
        for r in rows
    ]


def _owner_count(session: Session) -> int:
    return session.execute(
        text("SELECT count(*) FROM orgs.memberships WHERE role = 'owner'")
    ).scalar_one()


@router.get("", response_model=list[MemberOut])
def list_members(
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> list[MemberOut]:
    org_context(session, principal)
    return _members(session)


@router.patch("/{user_id}", response_model=MemberOut)
def change_role(
    user_id: uuid_mod.UUID,
    payload: MemberRoleIn,
    principal=Depends(require_owner),
    session: Session = Depends(get_session),
) -> MemberOut:
    org_context(session, principal)
    target = session.execute(
        text("SELECT * FROM orgs.memberships WHERE user_id = :uid FOR UPDATE"),
        {"uid": user_id},
    ).mappings().first()
    if target is None:
        raise ApiError(404, "member_not_found", "Участник не найден")
    if target.role == "owner":
        raise ApiError(409, "owner_immutable", "Роль владельца не изменяется через этот метод")
    session.execute(
        text("UPDATE orgs.memberships SET role = :role WHERE user_id = :uid"),
        {"role": payload.role, "uid": user_id},
    )
    audit.record(
        session,
        principal.org_id,
        principal.user_id,
        "member.role_change",
        "membership",
        str(user_id),
        {"role": payload.role},
    )
    updated = session.execute(
        text(
            "SELECT m.user_id, u.email, u.name, m.role, m.created_at "
            "FROM orgs.memberships m JOIN orgs.users u ON u.id = m.user_id "
            "WHERE m.user_id = :uid"
        ),
        {"uid": user_id},
    ).mappings().one()
    session.commit()
    return MemberOut(
        user_id=updated.user_id,
        email=updated.email,
        name=updated.name,
        role=updated.role,
        created_at=updated.created_at,
    )


@router.delete("/{user_id}", status_code=204)
def remove_member(
    user_id: uuid_mod.UUID,
    principal=Depends(require_owner),
    session: Session = Depends(get_session),
) -> None:
    """Удаление участника. Владелец не может удалить последнего владельца (себя)."""
    org_context(session, principal)
    target = session.execute(
        text("SELECT * FROM orgs.memberships WHERE user_id = :uid FOR UPDATE"),
        {"uid": user_id},
    ).mappings().first()
    if target is None:
        raise ApiError(404, "member_not_found", "Участник не найден")
    if target.role == "owner" and _owner_count(session) <= 1:
        raise ApiError(409, "last_owner", "Нельзя удалить последнего владельца организации")
    session.execute(
        text("DELETE FROM orgs.memberships WHERE user_id = :uid"), {"uid": user_id}
    )
    audit.record(
        session,
        principal.org_id,
        principal.user_id,
        "member.remove",
        "membership",
        str(user_id),
        {},
    )
    session.commit()
