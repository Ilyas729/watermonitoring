"""Внутренний API сервиса orgs — вызовы сервисов платформы по X-Internal-Token."""
from __future__ import annotations

import uuid as uuid_mod

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.errors import ApiError
from services.orgs.deps import get_session

router = APIRouter(prefix="/internal", tags=["Внутренний API"])


def _verify(request: Request, x_internal_token: str = Header(default="")) -> None:
    if x_internal_token != request.app.state.settings.internal_token:
        raise ApiError(401, "bad_internal_token", "Неверный внутренний токен сервиса")


@router.get("/orgs", dependencies=[Depends(_verify)])
def list_orgs(session: Session = Depends(get_session)) -> dict:
    """Организации с тарифом: retention-джоб telemetry, квоты отчётов (BASELINE §10)."""
    rows = session.execute(text("SELECT * FROM orgs.list_orgs_brief()")).mappings().all()
    return {
        "items": [
            {
                "org_id": str(r.org_id),
                "name": r.name,
                "slug": r.slug,
                "tariff": r.tariff,
            }
            for r in rows
        ]
    }


@router.get("/orgs/{org_id}", dependencies=[Depends(_verify)])
def org_brief(
    org_id: uuid_mod.UUID,
    session: Session = Depends(get_session),
) -> dict:
    """Тариф организации для квот и ретенции (equipment/telemetry/reports)."""
    row = session.execute(
        text("SELECT * FROM orgs.org_brief(:o)"), {"o": org_id}
    ).mappings().first()
    if row is None:
        return {"found": False}
    return {
        "found": True,
        "org_id": str(row.org_id),
        "name": row.name,
        "slug": row.slug,
        "tariff": row.tariff,
    }
