"""Внутренний API equipment: резолв ключа устройства, станции, usage, аудит.

Резолв (POST /internal/keys/resolve) вызывается сервисом telemetry при приёме
данных: единственный «кредит» вызова — знание хэша ключа (BASELINE §10).
Остальные эндпоинты работают с X-Org-Id и фильтруются RLS на своей стороне.
"""
from __future__ import annotations

import uuid as uuid_mod
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.database import set_rls
from common.errors import ApiError
from services.equipment.deps import get_session, internal_org_context

router = APIRouter(prefix="/internal", tags=["Внутренний API"])


def _verify_token(request: Request, x_internal_token: str = Header(default="")) -> None:
    if x_internal_token != request.app.state.settings.internal_token:
        raise ApiError(401, "bad_internal_token", "Неверный внутренний токен сервиса")


@router.post("/keys/resolve", dependencies=[Depends(_verify_token)])
def resolve_key(payload: dict, session: Session = Depends(get_session)) -> dict:
    """Хэш ключа -> станция + статус ключа + параметры (SECURITY DEFINER).

    active — принимать; grace — принимать до grace_until (ротация);
    revoked/истёкший grace — 404 (не раскрываем существование).
    """
    key_hash = (payload or {}).get("key_hash", "")
    if not key_hash:
        raise ApiError(422, "key_hash_required", "Не передан key_hash")
    row = session.execute(
        text("SELECT * FROM equipment.find_device_by_key(:h)"), {"h": key_hash}
    ).mappings().first()
    if row is None:
        raise ApiError(404, "key_not_found", "Ключ недействителен")
    if row.key_status == "grace" and row.grace_until and row.grace_until <= datetime.now(UTC):
        raise ApiError(404, "key_expired", "Grace-окно ключа истекло")
    if row.status != "active":
        raise ApiError(403, "station_disabled", "Станция отключена")
    params = session.execute(
        text("SELECT * FROM equipment.station_params_def(:s)"), {"s": row.station_id}
    ).mappings().all()
    return {
        "station_id": str(row.station_id),
        "org_id": str(row.org_id),
        "code": row.code,
        "name": row.name,
        "status": row.status,
        "expected_interval_s": row.expected_interval_s,
        "key_status": row.key_status,
        "grace_until": row.grace_until.isoformat() if row.grace_until else None,
        "params": [
            {"id": str(p.id), "code": p.code, "unit": p.unit,
             "min_value": p.min_value, "max_value": p.max_value}
            for p in params
        ],
    }


@router.get("/stations")
def internal_stations(
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Список станций организации (для сводного отчёта и портала)."""
    set_rls(session, **{"app.org_id": org_id})
    rows = session.execute(
        text(
            "SELECT id, org_id, code, name, status, expected_interval_s, created_at, disabled_at "
            "FROM equipment.stations WHERE deleted_at IS NULL ORDER BY name"
        )
    ).mappings().all()
    items = []
    for station in rows:
        params = session.execute(
            text(
                "SELECT id, code, unit, min_value, max_value FROM equipment.parameters "
                "WHERE station_id = :sid ORDER BY code"
            ),
            {"sid": str(station.id)},
        ).mappings().all()
        items.append(
            {
                "id": str(station.id),
                "org_id": str(station.org_id),
                "code": station.code,
                "name": station.name,
                "status": station.status,
                "expected_interval_s": station.expected_interval_s,
                "created_at": station.created_at.isoformat() if station.created_at else None,
                "disabled_at": station.disabled_at.isoformat() if station.disabled_at else None,
                "params": [
                    {"id": str(p.id), "code": p.code, "unit": p.unit,
                     "min_value": p.min_value, "max_value": p.max_value}
                    for p in params
                ],
            }
        )
    return {"items": items}


@router.get("/stations/{station_id}")
def internal_station(
    station_id: uuid_mod.UUID,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    set_rls(session, **{"app.org_id": org_id})
    station = session.execute(
        text("SELECT * FROM equipment.stations WHERE id = :sid AND deleted_at IS NULL"),
        {"sid": str(station_id)},
    ).mappings().first()
    if station is None:
        raise ApiError(404, "station_not_found", "Станция не найдена")
    params = session.execute(
        text(
            "SELECT id, code, unit, min_value, max_value FROM equipment.parameters "
            "WHERE station_id = :sid ORDER BY code"
        ),
        {"sid": str(station_id)},
    ).mappings().all()
    return {
        "id": str(station.id),
        "org_id": str(station.org_id),
        "code": station.code,
        "name": station.name,
        "status": station.status,
        "expected_interval_s": station.expected_interval_s,
        "created_at": station.created_at.isoformat() if station.created_at else None,
        "disabled_at": station.disabled_at.isoformat() if station.disabled_at else None,
        "params": [
            {"id": str(p.id), "code": p.code, "unit": p.unit,
             "min_value": p.min_value, "max_value": p.max_value}
            for p in params
        ],
    }


@router.get("/usage")
def internal_usage(
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Числитель квоты станций: все не удалённые станции, включая отключённые."""
    set_rls(session, **{"app.org_id": org_id})
    stations = session.execute(
        text("SELECT count(*) FROM equipment.stations WHERE deleted_at IS NULL")
    ).scalar_one()
    return {"stations": stations}


@router.get("/audit")
def internal_audit(
    limit: int = 500,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Журнал аудита оборудования для сводного экрана (B5)."""
    set_rls(session, **{"app.org_id": org_id})
    limit = max(1, min(limit, 500))
    rows = session.execute(
        text(
            "SELECT id, user_id, action, entity, entity_id, payload, created_at "
            "FROM equipment.audit_log ORDER BY created_at DESC LIMIT :n"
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
