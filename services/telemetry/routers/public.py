"""Публичный API телеметрии: сводка, активность станций, ряды, пропуски,
полнота, SSE-поток. Пути сгруппированы под /api/v1/telemetry (A1):
управление станциями — сервис equipment, чтение данных — здесь."""
from __future__ import annotations

import asyncio
import json
import uuid as uuid_mod
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from common.auth import decode_token
from common.errors import ApiError
from common.plans import retention_horizon
from common.times import parse_iso_ts
from services.telemetry import queries
from services.telemetry.deps import (
    get_session,
    org_context,
    read_principal_or_api_key,
    require_member,
)
from services.telemetry.schemas import (
    CompletenessOut,
    GapsOut,
    SeriesOut,
    SummaryOut,
)

router = APIRouter(prefix="/api/v1/telemetry", tags=["Телеметрия"])


def _station_row(request: Request, org_id: str, station_id: str) -> dict:
    """Станция от equipment с полями-датами в datetime (для queries)."""
    station = request.app.state.equipment.station(station_id, org_id)
    row = dict(station)
    for field in ("created_at", "disabled_at"):
        if isinstance(row.get(field), str):
            row[field] = datetime.fromisoformat(row[field])
    return row


def _station_params(request: Request, org_id: str, station_id: str, codes=None) -> list[dict]:
    """Параметры станции через equipment (RLS: чужая организация -> 404)."""
    station = request.app.state.equipment.station(station_id, org_id)
    params = [
        {"id": p["id"], "code": p["code"], "unit": p["unit"]}
        for p in station.get("params", [])
    ]
    if codes:
        wanted = {c.strip() for c in codes if c.strip()}
        params = [p for p in params if p["code"] in wanted] if wanted else params
    return params


def _clamp_to_retention(request: Request, org_id: str, start: datetime) -> datetime:
    """Окно чтения не старше горизонта ретенции плана («нет данных» за горизонтом)."""
    tariff = request.app.state.equipment.tariff(org_id)
    return queries.ensure_utc(max(start, retention_horizon(tariff)))


def _window(request: Request, org_id: str, t_from: str, t_to: str) -> tuple[datetime, datetime]:
    """Окно выборки. Формы времени: Z, %2B и сырой '+' (доходит пробелом —
    чинится общим парсером, §22 п. 27); наивные метки считаются UTC."""
    try:
        start = parse_iso_ts(t_from)
        end = parse_iso_ts(t_to)
    except ValueError as exc:
        raise ApiError(422, "bad_window", "Некорректный формат from/to (ISO-8601)") from exc
    if start >= end:
        raise ApiError(422, "bad_window", "Окно: from должно быть меньше to")
    if (end - start).days > 366:
        raise ApiError(422, "window_too_large", "Окно не может превышать 366 дней")
    return _clamp_to_retention(request, org_id, start), queries.ensure_utc(end)


@router.get("/summary", response_model=SummaryOut)
def summary(
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> SummaryOut:
    """Карточки дашборда организации: станции, активность, точки, полнота,
    открытые события (BASELINE §5 — четвёртый компонент)."""
    org_context(session, principal)
    row = session.execute(
        text("SELECT * FROM telemetry.operator_stats(24) WHERE org_id = :o"),
        {"o": principal.org_id},
    ).mappings().first()
    # Последняя точка — только канал устройства (§19.7): тестовые пакеты
    # песочницы не подменяют «живость» станции на дашборде.
    last_point_at = session.execute(
        text("SELECT max(ts) FROM telemetry.points WHERE source = 'device'")
    ).scalar()
    open_events = session.execute(
        text("SELECT count(*) FROM telemetry.threshold_events WHERE closed_at IS NULL")
    ).scalar_one()
    if row is None:
        return SummaryOut(
            stations_total=0,
            stations_active_24h=0,
            points_24h=0,
            points_prev_24h=0,
            avg_completeness_24h=0.0,
            open_events=int(open_events),
            last_point_at=last_point_at,
        )
    return SummaryOut(
        stations_total=row.stations_total,
        stations_active_24h=row.stations_active,
        points_24h=row.points_period,
        points_prev_24h=row.points_prev,
        avg_completeness_24h=round(float(row.avg_completeness), 4),
        open_events=int(open_events),
        last_point_at=last_point_at,
    )


@router.get("/stations/activity")
def stations_activity(
    request: Request,
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> dict:
    """Активность станций для реестра: последняя точка и точки за 24 ч
    (числители считаются по данным телеметрии, состав станций — equipment)."""
    org_context(session, principal)
    stations = request.app.state.equipment.stations(principal.org_id)
    pid_to_station = {}
    for station in stations:
        for param in station.get("params", []):
            pid_to_station[str(param["id"])] = str(station["id"])
    if not pid_to_station:
        return {"items": [
            {"station_id": str(s["id"]), "last_point_at": None, "points_24h": 0}
            for s in stations
        ]}
    rows = session.execute(
        text(
            "SELECT parameter_id, max(ts) AS last_ts, "
            "count(*) FILTER (WHERE ts > now() - interval '24 hours') AS points_24h "
            "FROM telemetry.points WHERE parameter_id = ANY(:pids) AND source = 'device' "
            "GROUP BY parameter_id"
        ),
        {"pids": list(pid_to_station)},
    ).mappings().all()
    by_station: dict[str, dict] = {
        str(s["id"]): {"station_id": str(s["id"]), "last_point_at": None, "points_24h": 0}
        for s in stations
    }
    for row in rows:
        station_id = pid_to_station.get(str(row.parameter_id))
        if station_id is None:
            continue
        item = by_station[station_id]
        if item["last_point_at"] is None or row.last_ts > item["last_point_at"]:
            item["last_point_at"] = row.last_ts
        item["points_24h"] += row.points_24h
    return {"items": list(by_station.values())}


@router.get("/stations/{station_id}/series", response_model=SeriesOut)
def get_series(
    station_id: uuid_mod.UUID,
    request: Request,
    t_from: str = "",
    t_to: str = "",
    codes: str = "",
    max_points: int = 2000,
    principal=Depends(read_principal_or_api_key),
    session: Session = Depends(get_session),
) -> SeriesOut:
    """Ряд значений по параметрам. Лимит 2000 точек НА ПАРАМЕТР (BASELINE §5):
    при превышении сервер агрегирует в бакеты (avg/min/max/n).
    Время t_from/t_to: ISO-8601; офсет — Z или %2B (сырой '+' принимается:
    в query он доходит пробелом и восстанавливается)."""
    org_context(session, principal)
    start, end = _window(request, principal.org_id, t_from or "", t_to or "")
    params = _station_params(request, principal.org_id, str(station_id),
                             codes.split(",") if codes else None)
    if not params:
        raise ApiError(404, "params_not_found", "Параметры не найдены")
    series = queries.fetch_series(session, params, start, end, max_points)
    return SeriesOut(
        station_id=uuid_mod.UUID(str(station_id)), from_=start, to=end, series=series
    )


@router.get("/stations/{station_id}/gaps", response_model=GapsOut)
def get_gaps(
    station_id: uuid_mod.UUID,
    request: Request,
    t_from: str,
    t_to: str,
    principal=Depends(read_principal_or_api_key),
    session: Session = Depends(get_session),
) -> GapsOut:
    """Пропуски между соседними точками (порог = 1.5 x ожидаемый интервал)."""
    org_context(session, principal)
    start, end = _window(request, principal.org_id, t_from, t_to)
    station = _station_row(request, principal.org_id, str(station_id))
    params = _station_params(request, principal.org_id, str(station_id))
    items = queries.find_gaps(session, params, start, end, station["expected_interval_s"])
    return GapsOut(station_id=uuid_mod.UUID(str(station_id)), items=items)


@router.get("/stations/{station_id}/completeness", response_model=CompletenessOut)
def get_completeness(
    station_id: uuid_mod.UUID,
    request: Request,
    t_from: str,
    t_to: str,
    principal=Depends(read_principal_or_api_key),
    session: Session = Depends(get_session),
) -> CompletenessOut:
    """Полнота приёма за активное окно станции (BASELINE §16)."""
    org_context(session, principal)
    start, end = _window(request, principal.org_id, t_from, t_to)
    station = _station_row(request, principal.org_id, str(station_id))
    params = _station_params(request, principal.org_id, str(station_id))
    result = queries.completeness(session, station, start, end, params)
    return CompletenessOut(
        station_id=uuid_mod.UUID(str(station_id)),
        window_from=result["window_from"],
        window_to=result["window_to"],
        active_window=result["active_window"],
        items=result["items"],
    )


@router.get("/stations/{station_id}/qc")
def get_qc(
    station_id: uuid_mod.UUID,
    request: Request,
    t_from: str,
    t_to: str,
    principal=Depends(read_principal_or_api_key),
    session: Session = Depends(get_session),
) -> dict:
    """QC-счётчики за окно (§8/§16, ревизия 5): валидные (g) и вне
    физического диапазона (s) — выбросы датчика видны в карточке станции
    рядом с полнотой приёма; из агрегатов они исключены (§19.7)."""
    org_context(session, principal)
    start, end = _window(request, principal.org_id, t_from, t_to)
    params = _station_params(request, principal.org_id, str(station_id))
    return {
        "station_id": str(station_id),
        "items": queries.qc_counters(session, params, start, end),
    }


@router.get("/stations/{station_id}/stream")
async def stream(
    station_id: uuid_mod.UUID,
    ticket: str,
    request: Request,
) -> StreamingResponse:
    """SSE-поток новых точек. Билет (typ=stream, TTL 60 c) выдаёт сервис orgs —
    EventSource не умеет заголовки, поэтому JWT передаётся в query."""
    claims = decode_token(ticket, request.app.state.key_provider, expected_typ="stream")
    if claims.get("st") != str(station_id):
        raise ApiError(403, "ticket_station_mismatch", "Билет выдан для другой станции")
    org_id = claims.get("org")
    codes = claims.get("codes") or []

    # Метаданные станции — один вызов equipment на всё соединение.
    station = request.app.state.equipment.station(str(station_id), org_id)
    params = [
        {"id": p["id"], "code": p["code"]}
        for p in station.get("params", [])
        if not codes or p["code"] in codes
    ]
    pids = [p["id"] for p in params]
    pid_to_code = {p["id"]: p["code"] for p in params}

    def poll(last_ts: datetime | None) -> dict:
        with request.app.state.session_factory() as poll_session:
            from common.database import set_rls

            set_rls(poll_session, **{"app.org_id": org_id})
            sql = (
                "SELECT ts, value, parameter_id FROM telemetry.points "
                "WHERE parameter_id = ANY(:pids) AND org_id = :org "
                "AND source = 'device'"
            )
            query_params: dict = {"pids": pids, "org": org_id}
            if last_ts is not None:
                sql += " AND ts > :last"
                query_params["last"] = last_ts
            sql += " ORDER BY ts LIMIT 1000"
            rows = poll_session.execute(text(sql), query_params).mappings().all()
            return {
                "points": [
                    {"code": pid_to_code.get(str(r.parameter_id)), "ts": r.ts.isoformat(), "v": r.value}
                    for r in rows
                ],
                "last_ts": rows[-1].ts if rows else last_ts,
            }

    def snapshot() -> dict:
        with request.app.state.session_factory() as snap_session:
            from common.database import set_rls

            set_rls(snap_session, **{"app.org_id": org_id})
            points = []
            for param_id in pids:
                row = snap_session.execute(
                    text(
                        "SELECT ts, value FROM telemetry.points WHERE parameter_id = :pid "
                        "AND source = 'device' ORDER BY ts DESC LIMIT 1"
                    ),
                    {"pid": param_id},
                ).mappings().first()
                if row:
                    points.append(
                        {"code": pid_to_code.get(param_id), "ts": row.ts.isoformat(), "v": row.value}
                    )
            return {"station_id": str(station_id), "points": points}

    async def event_stream():
        snap = await run_in_threadpool(snapshot)
        last_ts = max(
            (datetime.fromisoformat(p["ts"]) for p in snap["points"]), default=None
        )
        yield f"event: snapshot\ndata: {json.dumps(snap, ensure_ascii=False)}\n\n"
        idle = 0
        while True:
            if await request.is_disconnected():
                break
            await asyncio.sleep(2)
            batch = await run_in_threadpool(poll, last_ts)
            if batch["points"]:
                last_ts = batch["last_ts"]
                idle = 0
                yield f"event: points\ndata: {json.dumps(batch, ensure_ascii=False)}\n\n"
            else:
                idle += 2
                if idle >= 15:
                    yield ": keepalive\n\n"
                    idle = 0

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
