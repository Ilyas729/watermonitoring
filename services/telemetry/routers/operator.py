"""Панель оператора платформы: cross-организационная статистика (SECURITY DEFINER)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.auth import make_principal_dep
from services.telemetry.deps import get_session

require_operator = make_principal_dep(need_org=False, operator_only=True)

router = APIRouter(prefix="/api/v1/operator", tags=["Оператор платформы"])


@router.get("/stats")
def stats(
    hours: int = 24,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> dict:
    """Статистика по всем организациям за N часов (claim oper в JWT)."""
    hours = max(1, min(hours, 24 * 14))
    rows = session.execute(
        text("SELECT * FROM telemetry.operator_stats(:h)"), {"h": hours}
    ).mappings().all()
    return {
        "hours": hours,
        "items": [
            {
                "org_id": str(r.org_id),
                "org_name": r.org_name,
                "stations_total": r.stations_total,
                "stations_active": r.stations_active,
                "points_period": r.points_period,
                "points_prev": r.points_prev,
                "avg_completeness": round(float(r.avg_completeness), 4),
            }
            for r in rows
        ],
    }
