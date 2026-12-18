"""Внутренний API reports: числитель квоты отчётов и журнал аудита (для orgs)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.database import set_rls
from common.plans import msk_month_start
from services.reports.deps import get_session, internal_org_context

router = APIRouter(prefix="/internal", tags=["Внутренний API"])


@router.get("/usage")
def internal_usage(
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Числитель квоты: задания за календарный месяц (МСК)."""
    set_rls(session, **{"app.org_id": org_id})
    reports_month = session.execute(
        text("SELECT count(*) FROM reports.jobs WHERE created_at >= :m"),
        {"m": msk_month_start()},
    ).scalar_one()
    return {"reports_month": reports_month}


@router.get("/audit")
def internal_audit(
    limit: int = 500,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Журнал аудита отчётов для сводного экрана (B5)."""
    set_rls(session, **{"app.org_id": org_id})
    limit = max(1, min(limit, 500))
    rows = session.execute(
        text(
            "SELECT id, user_id, action, entity, entity_id, payload, created_at "
            "FROM reports.audit_log ORDER BY created_at DESC LIMIT :n"
        ),
        {"n": limit},
    ).mappings().all()
    return {
        "items": [
            {
                "id": r.id,
                "user_id": str(r.user_id) if r.user_id else None,
                "action": r.action,
                "entity": r.entity,
                "entity_id": r.entity_id,
                "payload": r.payload or {},
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
    }
