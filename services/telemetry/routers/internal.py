"""Внутренний API телеметрии: приём данных от станций и выборки для отчётов.

Приём (BASELINE §6/§8): ключ устройства резолвится в equipment (кэш 15 с),
идемпотентный upsert по (parameter_id, ts); квота сообщений в сутки (МСК)
считается по НОВЫМ точкам — дубликаты квоту не расходуют; превышение — 429
с Retry-After.

Ревизия 5 (B2/B4, §22 п. 31):
- /internal/data — тонкая обёртка над общим ядром приёма
  (services/telemetry/intake.py), канал устройства;
- выборки (series/gaps/completeness/qc-counters) получили флаг
  include_sandbox: по умолчанию точки песочницы исключены из агрегатов
  (§19.7), флаг включения передаёт воркер XLSX из формы отчёта (§6);
- /internal/corrections — журнал коррекций значений для столбца «Статус»
  листа «Часовые агрегаты» XLSX (§11, B4).
"""
from __future__ import annotations

import uuid as uuid_mod
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.database import set_rls
from common.errors import ApiError
from common.plans import msk_day_start
from common.times import parse_iso_ts
from services.telemetry import queries, rules_service
from services.telemetry.deps import get_session, internal_org_context
from services.telemetry.intake import run_intake
from services.telemetry.schemas import IntakeIn, IntakeOut

router = APIRouter(tags=["Внутренний API"])


def _window(t_from: str, t_to: str) -> tuple[datetime, datetime]:
    """Окно выборки для отчётов: Z, %2B и сырой '+' (доходит пробелом —
    чинится общим парсером, §22 п. 27); наивные метки считаются UTC."""
    try:
        return parse_iso_ts(t_from), parse_iso_ts(t_to)
    except ValueError as exc:
        raise ApiError(422, "bad_window", "Некорректный формат t_from/t_to (ISO-8601)") from exc


@router.post("/internal/data", response_model=IntakeOut)
def intake_data(
    request: Request,
    payload: IntakeIn,
    session: Session = Depends(get_session),
) -> IntakeOut:
    """Приём измерений станции (X-Station-Token — ключ устройства), канал
    device. Ядро — services/telemetry/intake.py; ответ всегда 200 (внутренний
    контракт CI/smoke; публичный /api/v1/ingest отдаёт 201/200 по §6)."""
    x_station_token = request.headers.get("X-Station-Token", "")
    result, _created = run_intake(request, session, payload, x_station_token, source="device")
    return result


# ---------- Выборки для сервиса отчётов (X-Internal-Token + X-Org-Id) ----------


@router.get("/internal/series")
def internal_series(
    station_id: uuid_mod.UUID,
    t_from: str,
    t_to: str,
    request: Request,
    codes: str = "",
    max_points: int = 2000,
    include_sandbox: bool = False,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Ряды станции для отчёта. X-Org-Id ставит контекст RLS; метаданные
    станции telemetry запрашивает у equipment (квоты и границы — там же).
    include_sandbox — флаг включения точек песочницы (§6, B2)."""
    set_rls(session, **{"app.org_id": org_id})
    start, end = _window(t_from, t_to)
    station = request.app.state.equipment.station(str(station_id), org_id)
    params = [
        {"id": p["id"], "code": p["code"], "unit": p["unit"]}
        for p in station.get("params", [])
    ]
    if codes:
        wanted = {c.strip() for c in codes.split(",") if c.strip()}
        params = [p for p in params if p["code"] in wanted] if wanted else params
    series = queries.fetch_series(session, params, start, end, max_points, include_sandbox=include_sandbox)
    return {
        "station_id": str(station_id),
        "from": start.isoformat(),
        "to": end.isoformat(),
        "series": series,
    }


@router.get("/internal/gaps")
def internal_gaps(
    station_id: uuid_mod.UUID,
    t_from: str,
    t_to: str,
    request: Request,
    include_sandbox: bool = False,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    set_rls(session, **{"app.org_id": org_id})
    start, end = _window(t_from, t_to)
    station = request.app.state.equipment.station(str(station_id), org_id)
    params = [
        {"id": p["id"], "code": p["code"], "unit": p["unit"]}
        for p in station.get("params", [])
    ]
    items = queries.find_gaps(
        session, params, start, end, station["expected_interval_s"],
        include_sandbox=include_sandbox,
    )
    return {"station_id": str(station_id), "items": items}


@router.get("/internal/completeness")
def internal_completeness(
    station_id: uuid_mod.UUID,
    t_from: str,
    t_to: str,
    request: Request,
    include_sandbox: bool = False,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    set_rls(session, **{"app.org_id": org_id})
    start, end = _window(t_from, t_to)
    station = dict(request.app.state.equipment.station(str(station_id), org_id))
    for field in ("created_at", "disabled_at"):
        if isinstance(station.get(field), str):
            station[field] = datetime.fromisoformat(station[field])
    params = [
        {"id": p["id"], "code": p["code"], "unit": p["unit"]}
        for p in station.get("params", [])
    ]
    result = queries.completeness(session, station, start, end, params, include_sandbox=include_sandbox)
    result["window_from"] = result["window_from"].isoformat()
    result["window_to"] = result["window_to"].isoformat()
    result["active_window"]["from"] = result["active_window"]["from"].isoformat()
    result["active_window"]["to"] = result["active_window"]["to"].isoformat()
    return result


# ---------- Квоты и аудит (вызывает orgs, BASELINE §6/§3) ----------


@router.get("/internal/usage")
def internal_usage(
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Числители квоты телеметрии: сообщения за сутки (МСК) и оценка объёма."""
    set_rls(session, **{"app.org_id": org_id})
    day_start = msk_day_start()
    points_today = session.execute(
        text(
            "SELECT COALESCE(sum(new_points), 0) FROM telemetry.intake_batches "
            "WHERE received_at >= :d",
        ),
        {"d": day_start},
    ).scalar_one() or 0
    rows_estimate = session.execute(
        text("SELECT count(*) FROM telemetry.points")
    ).scalar_one()
    # Оценка объёма: строка points ~60 байт (uuid+uuid+timestamptz+float+char) —
    # помечается как оценка (BASELINE §6).
    return {
        "points_today": int(points_today),
        "storage_estimate_bytes": int(rows_estimate * 60),
    }


@router.get("/internal/audit")
def internal_audit(
    limit: int = 500,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Журнал аудита телеметрии для сводного экрана (B5)."""
    set_rls(session, **{"app.org_id": org_id})
    limit = max(1, min(limit, 500))
    rows = session.execute(
        text(
            "SELECT id, user_id, action, entity, entity_id, payload, created_at "
            "FROM telemetry.audit_log ORDER BY created_at DESC LIMIT :n"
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


# ---------- Правила и события (контракты §10, вызывают equipment и reports) ----------


@router.get("/internal/rules")
def internal_rules(
    station_id: uuid_mod.UUID,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Правила станции для отчётов (линии норматива на графиках, §11)."""
    set_rls(session, **{"app.org_id": org_id})
    rules = rules_service.load_rules(session, str(station_id), only_enabled=False)
    return {
        "items": [
            {
                "id": str(r["id"]), "param_code": r["param_code"], "op": r["op"],
                "value_low": r["value_low"], "value_high": r["value_high"],
                "duration_sec": r["duration_sec"], "enabled": r["enabled"],
            }
            for r in rules
        ]
    }


@router.get("/internal/events")
def internal_events(
    station_id: uuid_mod.UUID,
    t_from: str,
    t_to: str,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """События станции за окно для XLSX «Превышения» и эпизодов PDF (§11)."""
    set_rls(session, **{"app.org_id": org_id})
    try:
        start, end = parse_iso_ts(t_from), parse_iso_ts(t_to)
    except ValueError as exc:
        raise ApiError(422, "bad_window", "Некорректный формат t_from/t_to") from exc
    rows = rules_service.events_for_station(
        session, str(station_id), t_from=start, t_to=end, limit=500
    )
    return {"items": [rules_service.event_to_dict(r) for r in rows]}


@router.get("/internal/qc-counters")
def internal_qc_counters(
    station_id: uuid_mod.UUID,
    t_from: str,
    t_to: str,
    request: Request,
    include_sandbox: bool = False,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """QC-счётчики станции за окно: валидные и вне физического диапазона (§8).
    Точки песочницы исключены по умолчанию (§19.7/§6)."""
    set_rls(session, **{"app.org_id": org_id})
    try:
        start, end = parse_iso_ts(t_from), parse_iso_ts(t_to)
    except ValueError as exc:
        raise ApiError(422, "bad_window", "Некорректный формат t_from/t_to") from exc
    station = request.app.state.equipment.station(str(station_id), org_id)
    params = [
        {"id": p["id"], "code": p["code"], "unit": p["unit"]}
        for p in station.get("params", [])
    ]
    return {"items": queries.qc_counters(session, params, start, end, include_sandbox=include_sandbox)}


@router.get("/internal/corrections")
def internal_corrections(
    station_id: uuid_mod.UUID,
    t_from: str,
    t_to: str,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Коррекции значений за окно (action='value.correct', §8) — источник
    столбца «Статус: исправлено / зафиксировано без правки» листа
    «Часовые агрегаты» XLSX (B4, §11). Время коррекции — по метке ts
    точки (payload), не по времени записи аудита."""
    set_rls(session, **{"app.org_id": org_id})
    try:
        start, end = parse_iso_ts(t_from), parse_iso_ts(t_to)
    except ValueError as exc:
        raise ApiError(422, "bad_window", "Некорректный формат t_from/t_to") from exc
    rows = session.execute(
        text(
            "SELECT payload->>'param_code' AS code, (payload->>'ts')::timestamptz AS ts, "
            "payload->>'reason' AS reason "
            "FROM telemetry.audit_log "
            "WHERE action = 'value.correct' AND entity = 'point' "
            "AND payload->>'station_id' = :sid "
            "AND (payload->>'ts')::timestamptz >= :f "
            "AND (payload->>'ts')::timestamptz < :t "
            "ORDER BY ts"
        ),
        {"sid": str(station_id), "f": start, "t": end},
    ).mappings().all()
    return {
        "items": [
            {"param_code": r.code, "ts": r.ts.isoformat(), "reason": r.reason}
            for r in rows
        ]
    }


@router.post("/internal/data/rules/bulk")
def internal_rules_bulk(
    payload: dict,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Идемпотентная замена правил станции (контракт §10.3, equipment ← telemetry).

    Вызывается при создании станции и кнопкой повтора; открытые события
    закрываются с причиной, старые правила заменяются. X-Org-Id задаёт
    контекст RLS (defense in depth: совпадение org_id станции проверяет RLS).
    """
    station_id = (payload or {}).get("station_id", "")
    rules = (payload or {}).get("rules", [])
    if not station_id:
        raise ApiError(422, "station_id_required", "Не передан station_id")
    set_rls(session, **{"app.org_id": org_id})
    inserted = rules_service.replace_rules_bulk(
        session, org_id, str(station_id), rules
    )
    session.commit()
    return {"station_id": station_id, "applied": inserted}


@router.post("/internal/events/close-station")
def internal_events_close_station(
    payload: dict,
    org_id: str = Depends(internal_org_context),
    session: Session = Depends(get_session),
) -> dict:
    """Закрытие открытых событий станции с причиной (отключение станции — §8)."""
    station_id = (payload or {}).get("station_id", "")
    reason = (payload or {}).get("reason") or "станция отключена"
    if not station_id:
        raise ApiError(422, "station_id_required", "Не передан station_id")
    set_rls(session, **{"app.org_id": org_id})
    closed = rules_service.close_open_events(
        session, org_id, str(station_id), reason, None
    )
    session.commit()
    return {"station_id": station_id, "closed": closed}
