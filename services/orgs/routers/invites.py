"""Приглашения в организацию."""
from __future__ import annotations

import uuid as uuid_mod
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from common.auth import Principal
from common.errors import ApiError
from common.plans import limits_for
from services.orgs import audit
from services.orgs.deps import get_session, org_context, require_any_user, require_member, require_operator
from services.orgs.schemas import InviteCreatedOut, InviteIn, InviteOut
from services.orgs.security import new_invite_token, sha256_hex

router = APIRouter(prefix="/api/v1/orgs/invites", tags=["Приглашения"])


def _row_to_out(row) -> InviteOut:
    return InviteOut(
        id=row.id,
        email=row.email,
        role=row.role,
        created_at=row.created_at,
        expires_at=row.expires_at,
        accepted_at=row.accepted_at,
        revoked=row.expires_at <= datetime.now(UTC) and row.accepted_at is None,
    )


@router.post("", response_model=InviteCreatedOut, status_code=201)
def create_invite(
    payload: InviteIn,
    request: Request,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> InviteCreatedOut:
    org_context(session, principal)
    # Квота пользователей плана (BASELINE §6): приглашение не выдаётся,
    # если лимит состава уже исчерпан (проверка повторяется при принятии).
    members = session.execute(text("SELECT count(*) FROM orgs.memberships")).scalar_one()
    tariff = session.execute(
        text("SELECT tariff FROM orgs.organizations WHERE id = :oid"), {"oid": principal.org_id}
    ).scalar_one_or_none()
    if members >= limits_for(tariff).users:
        raise ApiError(
            409, "quota_exceeded",
            f"Лимит пользователей плана ({limits_for(tariff).users}) исчерпан",
        )
    org_name = session.execute(
        text("SELECT name FROM orgs.organizations WHERE id = :oid"), {"oid": principal.org_id}
    ).scalar_one()
    token, token_hash = new_invite_token()
    row = session.execute(
        text(
            "INSERT INTO orgs.invites (org_id, email, role, token_hash, invited_by) "
            "VALUES (:org_id, :email, :role, :token_hash, :invited_by) "
            "RETURNING id, email, role, created_at, expires_at, accepted_at"
        ),
        {
            "org_id": principal.org_id,
            "email": payload.email.lower(),
            "role": payload.role,
            "token_hash": token_hash,
            "invited_by": principal.user_id,
        },
    ).mappings().one()
    audit.record(
        session, principal.org_id, principal.user_id, "invite.create", "invite", str(row.id),
        {"email": payload.email, "role": payload.role},
    )
    session.commit()

    base = request.app.state.settings.portal_base_url.rstrip("/")
    url = f"{base}/invite?token={token}"
    request.app.state.email.send(
        to=payload.email,
        subject=f"Приглашение в «{org_name}» — ГидроМонитор",
        body=(
            f"Здравствуйте!\n\n"
            f"Вас пригласили в организацию «{org_name}» "
            f"на платформе ГидроМонитор (роль: {payload.role}).\n\n"
            f"Чтобы присоединиться, зарегистрируйтесь или войдите и откройте ссылку:\n"
            f"{url}\n\n"
            f"Ссылка действует 7 дней."
        ),
    )
    out = _row_to_out(row)
    return InviteCreatedOut(**out.model_dump(), url=url)


@router.get("", response_model=list[InviteOut])
def list_invites(
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> list[InviteOut]:
    org_context(session, principal)
    rows = session.execute(
        text(
            "SELECT id, email, role, created_at, expires_at, accepted_at "
            "FROM orgs.invites ORDER BY created_at DESC"
        )
    ).mappings().all()
    return [_row_to_out(r) for r in rows]


@router.delete("/{invite_id}", status_code=204)
def revoke_invite(
    invite_id: uuid_mod.UUID,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> None:
    org_context(session, principal)
    result = session.execute(
        text("UPDATE orgs.invites SET expires_at = now() WHERE id = :iid AND accepted_at IS NULL"),
        {"iid": invite_id},
    )
    if result.rowcount == 0:
        raise ApiError(404, "invite_not_found", "Приглашение не найдено или уже принято")
    audit.record(
        session, principal.org_id, principal.user_id, "invite.revoke", "invite", str(invite_id), {}
    )
    session.commit()


@router.post("/accept", status_code=200)
def accept_invite(
    payload: dict,
    principal: Principal = Depends(require_any_user),
    session: Session = Depends(get_session),
):
    """Принятие приглашения текущим пользователем (SECURITY DEFINER)."""
    token = payload.get("token", "")
    if not token:
        raise ApiError(422, "token_required", "Не передан токен приглашения")
    try:
        row = session.execute(
            text("SELECT * FROM orgs.accept_invite(:h, :u)"),
            {"h": sha256_hex(token), "u": principal.user_id},
        ).mappings().first()
        session.commit()
    except DBAPIError as exc:
        session.rollback()
        message = str(exc.orig)
        if "invite_not_found" in message:
            raise ApiError(404, "invite_not_found", "Приглашение не найдено") from exc
        if "invite_used" in message:
            raise ApiError(409, "invite_used", "Приглашение уже использовано") from exc
        if "invite_expired" in message:
            raise ApiError(410, "invite_expired", "Срок действия приглашения истёк") from exc
        raise ApiError(500, "internal", "Внутренняя ошибка") from exc
    return {"org_id": row.v_org_id, "role": row.v_role}
