"""Публичный JWKS-эндпоинт (RFC 7517) для проверки подписи access-токенов."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from services.orgs import tokens
from services.orgs.deps import get_session

router = APIRouter(prefix="/api/v1/auth", tags=["Аутентификация"])


@router.get("/jwks")
def jwks(session: Session = Depends(get_session)) -> dict:
    rows = session.execute(
        text("SELECT kid, public_pem FROM auth.keys WHERE active ORDER BY created_at DESC")
    ).mappings().all()
    return {"keys": [tokens.jwk_from_pem(r.kid, r.public_pem) for r in rows]}
