"""Подтверждение e-mail и сброс пароля по почтовым токенам."""
from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.errors import ApiError
from services.orgs import tokens
from services.orgs.deps import get_session, require_any_user
from services.orgs.schemas import EmailOnlyIn, ResetConfirmIn, VerifyConfirmIn
from services.orgs.security import hash_password, password_policy_ok

router = APIRouter(prefix="/api/v1/auth", tags=["Аккаунт"])


def _issue_email_token(
    session: Session, user_id: str, kind: str, ttl: timedelta
) -> str:
    token = secrets.token_urlsafe(32)
    session.execute(
        text(
            "INSERT INTO auth.email_tokens (user_id, kind, token_hash, expires_at) "
            "VALUES (:u, :k, :h, :e)"
        ),
        {
            "u": user_id,
            "k": kind,
            "h": tokens.sha256_hex(token),
            "e": datetime.now(UTC) + ttl,
        },
    )
    return token


def _consume_email_token(session: Session, token: str, kind: str) -> str:
    row = session.execute(
        text(
            "SELECT * FROM auth.email_tokens "
            "WHERE token_hash = :h AND kind = :k AND used_at IS NULL AND expires_at > now()"
        ),
        {"h": tokens.sha256_hex(token), "k": kind},
    ).mappings().first()
    if row is None:
        raise ApiError(400, "bad_token", "Токен недействителен или истёк")
    session.execute(
        text("UPDATE auth.email_tokens SET used_at = now() WHERE id = :tid"), {"tid": row.id}
    )
    return str(row.user_id)


@router.post("/verify-email/request", status_code=202)
def request_verification(
    request: Request,
    principal=Depends(require_any_user),
    session: Session = Depends(get_session),
) -> dict:
    token = _issue_email_token(session, principal.user_id, "verify", timedelta(hours=24))
    session.commit()
    base = request.app.state.settings.portal_base_url.rstrip("/")
    request.app.state.email.send(
        to=principal.claims.get("email", "user"),
        subject="Подтверждение e-mail — ГидроМонитор",
        body=(
            "Здравствуйте!\n\n"
            f"Для подтверждения адреса откройте ссылку:\n{base}/verify?token={token}\n\n"
            "Ссылка действует 24 часа."
        ),
    )
    return {"status": "sent"}


@router.post("/verify-email/confirm", status_code=200)
def confirm_verification(
    payload: VerifyConfirmIn, session: Session = Depends(get_session)
) -> dict:
    user_id = _consume_email_token(session, payload.token, "verify")
    session.execute(
        text("UPDATE orgs.users SET email_verified_at = now() WHERE id = :u AND email_verified_at IS NULL"),
        {"u": user_id},
    )
    session.commit()
    return {"verified": True}


@router.post("/password-reset/request", status_code=202)
def request_reset(
    payload: EmailOnlyIn,
    request: Request,
    session: Session = Depends(get_session),
) -> dict:
    """Всегда отвечает 202 — не раскрывает, зарегистрирован ли адрес."""
    user = session.execute(
        text("SELECT * FROM orgs.user_by_email(:e)"), {"e": payload.email}
    ).mappings().first()
    if user is not None:
        token = _issue_email_token(session, str(user.id), "reset", timedelta(hours=1))
        session.commit()
        base = request.app.state.settings.portal_base_url.rstrip("/")
        request.app.state.email.send(
            to=payload.email,
            subject="Сброс пароля — ГидроМонитор",
            body=(
                "Здравствуйте!\n\n"
                f"Для установки нового пароля откройте ссылку:\n{base}/reset?token={token}\n\n"
                "Если вы не запрашивали сброс, игнорируйте это письмо.\n"
                "Ссылка действует 1 час."
            ),
        )
    return {"status": "sent"}


@router.post("/password-reset/confirm", status_code=200)
def confirm_reset(
    payload: ResetConfirmIn, session: Session = Depends(get_session)
) -> dict:
    if not password_policy_ok(payload.new_password):
        raise ApiError(422, "weak_password", "Пароль: минимум 8 символов, буквы и цифры")
    user_id = _consume_email_token(session, payload.token, "reset")
    session.execute(
        text("UPDATE orgs.users SET password_hash = :h WHERE id = :u"),
        {"h": hash_password(payload.new_password), "u": user_id},
    )
    # Все сессии пользователя отзываются: пароль сменился — выход со всех устройств
    session.execute(
        text("UPDATE auth.sessions SET revoked_at = now() WHERE user_id = :u AND revoked_at IS NULL"),
        {"u": user_id},
    )
    session.commit()
    return {"reset": True}
