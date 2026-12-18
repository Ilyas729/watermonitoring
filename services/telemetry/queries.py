"""Выборки телеметрии: ряды с ограничением точек, пропуски, полнота.

Лимит точек применяется НА ПАРАМЕТР (BASELINE §5, J-4): если точек в окне
больше max_points, сервер агрегирует в «ровные» бакеты и возвращает
усреднённые значения вместе с min/max/count.

Семантика окон (BASELINE §22/J-18): ts >= from AND ts < to — правая граница
ИСКЛЮЧЕНА. Сетка бакетов суток выравнивается по календарю МСК: суточные
бакеты начинаются в 00:00 Europe/Moscow (не в полночь UTC), часовые —
совпадают с UTC-сеткой (смещение МСК кратно часу).
"""
from __future__ import annotations

import math
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

NICE_STEPS = [
    1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600,
    7200, 10800, 21600, 43200, 86400, 172800, 604800,
]

DEFAULT_MAX_POINTS = 2000  # лимит по умолчанию и максимум — 2000 точек на параметр

DAY_STEP_S = 86400


def ensure_utc(value: datetime) -> datetime:
    """Наивные метки считаем UTC (суточные отчёты приходят без зоны)."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def snap_bucket(seconds: float) -> int:
    for step in NICE_STEPS:
        if step >= seconds:
            return step
    return NICE_STEPS[-1]


def _bucket_expr(bucket_s: int) -> str:
    """SQL-выражение начала бакета: для суточных и более — календарь МСК,
    для часовых и меньше — сетка эпохи (смещение МСК кратно часу)."""
    if bucket_s >= DAY_STEP_S:
        return "date_trunc('day', ts AT TIME ZONE 'Europe/Moscow') AT TIME ZONE 'Europe/Moscow'"
    return "to_timestamp(floor(extract(epoch FROM ts) / :bs) * :bs)"


def _source_filter(include_sandbox: bool) -> str:
    """Фильтр канала приёма (§19.7): по умолчанию точки песочницы исключены;
    include_sandbox добавляет их к устройству (флаг формы отчёта, §6/B2)."""
    return "" if include_sandbox else " AND source = 'device'"


def fetch_series(
    session: Session,
    station_params: list[dict],
    t_from: datetime,
    t_to: datetime,
    max_points: int = DEFAULT_MAX_POINTS,
    include_sandbox: bool = False,
) -> list[dict]:
    """Ряды по каждому параметру; при превышении лимита — агрегация в бакеты.

    Агрегаты — только по валидным значениям канала устройства: quality='g'
    AND source='device' (BASELINE §8, инвариант §19.7 — out_of_range и
    песочница исключены из агрегатов; QC-счётчики — queries.qc_counters).
    """
    t_from, t_to = ensure_utc(t_from), ensure_utc(t_to)
    max_points = max(1, min(max_points, DEFAULT_MAX_POINTS))
    span = max(1.0, (t_to - t_from).total_seconds())
    source_filter = _source_filter(include_sandbox)
    result = []
    for param in station_params:
        raw_count = session.execute(
            text(
                "SELECT count(*) FROM telemetry.points "
                "WHERE parameter_id = :pid AND ts >= :f AND ts < :t AND quality = 'g'"
                + source_filter
            ),
            {"pid": param["id"], "f": t_from, "t": t_to},
        ).scalar_one()

        if raw_count == 0:
            result.append(
                {"code": param["code"], "unit": param["unit"], "bucket_s": 0,
                 "raw_points": 0, "points": []}
            )
            continue

        if raw_count <= max_points:
            rows = session.execute(
                text(
                    "SELECT ts, value FROM telemetry.points "
                    "WHERE parameter_id = :pid AND ts >= :f AND ts < :t AND quality = 'g'"
                    + source_filter
                    + " ORDER BY ts"
                ),
                {"pid": param["id"], "f": t_from, "t": t_to},
            ).mappings().all()
            points = [{"ts": r.ts, "v": r.value, "min": None, "max": None, "n": None} for r in rows]
            bucket_s = 0
        else:
            bucket_s = snap_bucket(math.ceil(span / max_points))
            rows = session.execute(
                text(
                    f"SELECT {_bucket_expr(bucket_s)} AS b, "
                    "avg(value) AS v, min(value) AS mn, max(value) AS mx, count(*) AS n "
                    "FROM telemetry.points "
                    "WHERE parameter_id = :pid AND ts >= :f AND ts < :t AND quality = 'g'"
                    + source_filter
                    + " GROUP BY 1 ORDER BY 1"
                ),
                {"pid": param["id"], "f": t_from, "t": t_to}
                | ({"bs": bucket_s} if bucket_s < DAY_STEP_S else {}),
            ).mappings().all()
            points = [
                {"ts": r.b, "v": float(r.v), "min": float(r.mn), "max": float(r.mx), "n": int(r.n)}
                for r in rows
            ]
        result.append(
            {
                "code": param["code"],
                "unit": param["unit"],
                "bucket_s": bucket_s,
                "raw_points": raw_count,
                "points": points,
            }
        )
    return result


def qc_counters(
    session: Session,
    station_params: list[dict],
    t_from: datetime,
    t_to: datetime,
    include_sandbox: bool = False,
) -> list[dict]:
    """QC-счётчики за окно: валидные (g) и вне физического диапазона (s)
    по каждому параметру (BASELINE §8/§16: QC — отдельно от агрегатов).
    Точки песочницы исключены по умолчанию (§19.7 — тестовые данные
    не выглядят выбросами датчиков)."""
    t_from, t_to = ensure_utc(t_from), ensure_utc(t_to)
    source_filter = _source_filter(include_sandbox)
    items = []
    for param in station_params:
        rows = session.execute(
            text(
                "SELECT quality, count(*) AS n FROM telemetry.points "
                "WHERE parameter_id = :pid AND ts >= :f AND ts < :t"
                + source_filter
                + " GROUP BY quality"
            ),
            {"pid": param["id"], "f": t_from, "t": t_to},
        ).all()
        counts = {quality: int(n) for quality, n in rows}
        items.append(
            {
                "code": param["code"],
                "unit": param["unit"],
                "ok": counts.get("g", 0),
                "out_of_range": counts.get("s", 0),
            }
        )
    return items


def find_gaps(
    session: Session,
    station_params: list[dict],
    t_from: datetime,
    t_to: datetime,
    expected_interval_s: int,
    threshold_multiplier: float = 1.5,
    include_sandbox: bool = False,
) -> list[dict]:
    """Пропуски между соседними точками (окно лагов). Границы окна не учитываются
    как пропуски — покрытие окна оценивает полнота (BASELINE §16). Точки
    песочницы не маскируют пропуски устройства (§19.7)."""
    t_from, t_to = ensure_utc(t_from), ensure_utc(t_to)
    threshold = max(1, expected_interval_s) * threshold_multiplier
    source_filter = _source_filter(include_sandbox)
    result = []
    for param in station_params:
        rows = session.execute(
            text(
                "SELECT ts, lag(ts) OVER (ORDER BY ts) AS prev_ts "
                "FROM telemetry.points "
                "WHERE parameter_id = :pid AND ts >= :f AND ts < :t"
                + source_filter
            ),
            {"pid": param["id"], "f": t_from, "t": t_to},
        ).mappings().all()
        gaps = []
        for row in rows:
            if row.prev_ts is None:
                continue
            delta = (row.ts - row.prev_ts).total_seconds()
            if delta > threshold:
                missing = max(1, int(delta // expected_interval_s) - 1)
                gaps.append(
                    {
                        "from": row.prev_ts,
                        "to": row.ts,
                        "duration_s": delta,
                        "missing_est": missing,
                    }
                )
        result.append(
            {
                "code": param["code"],
                "unit": param["unit"],
                "expected_interval_s": expected_interval_s,
                "gaps": gaps,
            }
        )
    return result


def completeness(
    session: Session,
    station: dict,
    t_from: datetime,
    t_to: datetime,
    station_params: list[dict],
    include_sandbox: bool = False,
) -> dict:
    """Полнота = получено/ожидалось за АКТИВНОЕ окно станции (BASELINE §16):
    окно обрезается по created_at и disabled_at, поэтому «новая» и
    «отключённая» станции оцениваются по фактическому периоду жизни.
    Полнота 1.000 при expected=0 помечается как вырожденный случай.
    Точки песочницы в числителе не считаются (§19.7) — иначе тестовые
    пакеты рисовали бы ложную полноту приёма."""
    t_from, t_to = ensure_utc(t_from), ensure_utc(t_to)
    active_from = max(t_from, ensure_utc(station["created_at"]))
    active_to = min(t_to, ensure_utc(station["disabled_at"]) if station["disabled_at"] else t_to)
    active_seconds = max(0.0, (active_to - active_from).total_seconds())
    interval = max(1, station["expected_interval_s"])
    source_filter = _source_filter(include_sandbox)

    items = []
    for param in station_params:
        received = session.execute(
            text(
                "SELECT count(*) FROM telemetry.points "
                "WHERE parameter_id = :pid AND ts >= :f AND ts < :t"
                + source_filter
            ),
            {"pid": param["id"], "f": t_from, "t": t_to},
        ).scalar_one()
        expected = int(active_seconds // interval) if active_seconds > 0 else 0
        if expected > 0:
            value = min(1.0, received / expected)
            degenerate = False
        else:
            value = 1.0 if received > 0 else None
            degenerate = received > 0
        items.append(
            {
                "code": param["code"],
                "unit": param["unit"],
                "expected": expected,
                "received": received,
                "completeness": value,
                "degenerate_full": degenerate,
            }
        )
    return {
        "window_from": t_from,
        "window_to": t_to,
        "active_window": {
            "from": active_from,
            "to": active_to,
            "seconds": active_seconds,
        },
        "items": items,
    }
