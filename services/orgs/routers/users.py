"""Профиль текущего пользователя."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.errors import ApiError
from services.orgs.deps import get_session, require_any_user
from services.orgs.schemas import MeOut, NameUpdateIn, PasswordChangeIn
from services.orgs.security import hash_password, password_policy_ok, verify_password

router = APIRouter(prefix="/api/v1/users", tags=["Пользователи"])


@router.get("/me", response_model=MeOut)
def me(principal=Depends(require_any_user), session: Session = Depends(get_session)) -> MeOut:
    user = session.execute(
        text("SELECT * FROM orgs.user_by_id(:uid)"), {"uid": principal.user_id}
    ).mappings().first()
    if user is None:
        raise ApiError(404, "user_not_found", "Пользователь не найден")
    memberships = session.execute(
        text("SELECT * FROM orgs.memberships_for_user(:uid)"), {"uid": principal.user_id}
    ).mappings().all()
    return MeOut(
        id=user.id,
        email=user.email,
        name=user.name,
        is_operator=user.is_operator,
        email_verified=user.email_verified_at is not None,
        memberships=[
            {
                "org_id": m.org_id,
                "org_name": m.org_name,
                "slug": m.slug,
                "tariff": m.tariff,
                "role": m.role,
                "created_at": m.created_at,
            }
            for m in memberships
        ],
    )


@router.patch("/me")
def update_name(
    payload: NameUpdateIn,
    principal=Depends(require_any_user),
    session: Session = Depends(get_session),
) -> dict:
    session.execute(
        text("UPDATE orgs.users SET name = :name WHERE id = :uid"),
        {"name": payload.name, "uid": principal.user_id},
    )
    session.commit()
    return {"ok": True}


@router.post("/password", status_code=204)
def change_password(
    payload: PasswordChangeIn,
    principal=Depends(require_any_user),
    session: Session = Depends(get_session),
) -> None:
    if not password_policy_ok(payload.new_password):
        raise ApiError(422, "weak_password", "Пароль: минимум 8 символов, буквы и цифры")
    user = session.execute(
        text("SELECT * FROM orgs.user_by_id(:uid)"), {"uid": principal.user_id}
    ).mappings().first()
    if user is None or not verify_password(payload.current_password, user.password_hash):
        raise ApiError(401, "wrong_password", "Текущий пароль неверен")
    session.execute(
        text("UPDATE orgs.users SET password_hash = :h WHERE id = :uid"),
        {"h": hash_password(payload.new_password), "uid": principal.user_id},
    )
    session.commit()
