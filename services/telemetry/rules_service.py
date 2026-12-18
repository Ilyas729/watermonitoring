"""Сервисный слой правил: загрузка, оценка при приёме, применение переходов.

Используется транзакцией приёма (internal.py) и bulk-эндпоинтом правил.
Событие хранит собственный снимок (param_code, пороги, экстремумы, сторона),
поэтому история не искажается при изменении или удалении правила (§8).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from services.telemetry.rules_engine import (
    EpisodeEngine,
    RuleConfig,
    RuleRuntimeState,
    backfill_cutoff,
)


def load_rules(session: Session, station_id: str, only_enabled: bool = True) -> list[dict]:
    """Правила станции в контексте RLS (org_id уже выставлен)."""
    query = (
        "SELECT id, param_code, op, value_low, value_high, duration_sec, "
        "hysteresis_pct, close_delay_sec, enabled "
        "FROM telemetry.threshold_rules WHERE station_id = :sid"
    )
    if only_enabled:
        query += " AND enabled"
    query += " ORDER BY param_code"
    rows = session.execute(text(query), {"sid": station_id}).mappings().all()
    return [dict(r) for r in rows]


def _load_or_create_state(
    session: Session, org_id: str, station_id: str, rule: dict
) -> dict:
    """Строка rule_state правила; INSERT .. ON CONFLICT + SELECT FOR UPDATE
    сериализует конкурирующие приёмы одной станции."""
    session.execute(
        text(
            "INSERT INTO telemetry.rule_state (rule_id, org_id, station_id, param_code) "
            "VALUES (:rid, :org, :sid, :code) ON CONFLICT (rule_id) DO NOTHING"
        ),
        {"rid": rule["id"], "org": org_id, "sid": station_id, "code": rule["param_code"]},
    )
    return dict(
        session.execute(
            text(
                "SELECT * FROM telemetry.rule_state WHERE rule_id = :rid FOR UPDATE"
            ),
            {"rid": rule["id"]},
        ).mappings().one()
    )


def _persist_state(session: Session, rule_id: str, engine: EpisodeEngine) -> None:
    state = engine.state
    session.execute(
        text(
            """
            UPDATE telemetry.rule_state SET
                in_episode = :in_ep, event_id = :eid, run_started_at = :run_at,
                exceed_seconds = :exceed, extremum_min = :ex_min, extremum_max = :ex_max,
                pending_close_since = :pending, last_ts = :last_ts, last_value = :last_v,
                updated_at = now()
            WHERE rule_id = :rid
            """
        ),
        {
            "rid": rule_id,
            "in_ep": state.in_episode,
            "eid": state.event_id,
            "run_at": state.run_started_at,
            "exceed": state.exceed_seconds,
            "ex_min": state.extremum_min,
            "ex_max": state.extremum_max,
            "pending": state.pending_close_since,
            "last_ts": state.last_ts,
            "last_v": state.last_value,
        },
    )


def evaluate_intake(
    session: Session,
    org_id: str,
    station_id: str,
    poll_interval_s: int,
    param_units: dict[str, str],
    rows: list[dict],
    now: datetime,
) -> int:
    """Оценивает правила станции по принятым точкам (в той же транзакции).

    rows: [{code, ts, v, q}] — точки батча в произвольном порядке.
    Возвращает число открытых событий. Исторические пакеты (ts старше
    2 x poll_interval на момент приёма, §8) правилами не оцениваются.
    """
    rules = load_rules(session, station_id, only_enabled=True)
    if not rules:
        return 0

    cutoff = backfill_cutoff(poll_interval_s, now)
    by_code: dict[str, list[dict]] = {}
    for row in rows:
        if row["ts"] < cutoff:
            continue  # is_backfill: ряды/агрегаты — да, события — нет (§8)
        by_code.setdefault(row["code"], []).append(row)

    opened = 0
    for rule in rules:
        points = by_code.get(rule["param_code"])
        if not points:
            continue
        state_row = _load_or_create_state(session, org_id, station_id, rule)
        state = RuleRuntimeState(
            in_episode=state_row["in_episode"],
            event_id=str(state_row["event_id"]) if state_row["event_id"] else None,
            run_started_at=state_row["run_started_at"],
            exceed_seconds=state_row["exceed_seconds"] or 0.0,
            extremum_min=state_row["extremum_min"],
            extremum_max=state_row["extremum_max"],
            pending_close_since=state_row["pending_close_since"],
            last_ts=state_row["last_ts"],
            last_value=state_row["last_value"],
        )
        if state.event_id is not None and not state.in_episode:
            state.event_id = None  # защита от рассинхрона старых данных

        config = RuleConfig(
            rule_id=str(rule["id"]),
            param_code=rule["param_code"],
            op=rule["op"],
            value_low=rule["value_low"],
            value_high=rule["value_high"],
            duration_sec=rule["duration_sec"],
            hysteresis_pct=rule["hysteresis_pct"],
            close_delay_sec=rule["close_delay_sec"],
            enabled=rule["enabled"],
        )
        engine = EpisodeEngine(config, state)
        # сортировка по ts внутри пачки — последовательное обновление (§8)
        for point in sorted(points, key=lambda p: p["ts"]):
            for transition in engine.feed(point["ts"], point["v"], point["q"]):
                if transition.kind == "open":
                    event_id = _open_event(
                        session, org_id, station_id, rule, transition,
                        param_units.get(rule["param_code"], ""),
                    )
                    state.event_id = event_id
                    opened += 1
                else:
                    _close_event(session, transition)
        # открытый эпизод: снимок события (экстремумы, длительность, последняя
        # точка) актуализируется — дашборд и XLSX видят живые данные (§8/§11)
        if state.in_episode and state.event_id:
            _refresh_open_event(session, state)
        _persist_state(session, str(rule["id"]), engine)
    return opened


def _open_event(
    session: Session, org_id: str, station_id: str, rule: dict, transition, unit: str
) -> str:
    row = session.execute(
        text(
            """
            INSERT INTO telemetry.threshold_events
                (org_id, station_id, rule_id, param_code, unit, op, side,
                 norm_low, norm_high, opened_at, extremum_min, extremum_max,
                 exceed_seconds, last_ts, last_value)
            VALUES (:org, :sid, :rid, :code, :unit, :op, :side,
                    :nlow, :nhigh, :opened_at, :ex_min, :ex_max,
                    :exceed, :last_ts, :last_v)
            RETURNING id
            """
        ),
        {
            "org": org_id,
            "sid": station_id,
            "rid": rule["id"],
            "code": rule["param_code"],
            "unit": unit,
            "op": rule["op"],
            "side": transition.side,
            "nlow": rule["value_low"],
            "nhigh": rule["value_high"],
            "opened_at": transition.opened_at,
            "ex_min": transition.extremum_min,
            "ex_max": transition.extremum_max,
            "exceed": transition.exceed_seconds,
            "last_ts": transition.at,
            "last_v": None,
        },
    ).scalar_one()
    return str(row)


def _close_event(session: Session, transition) -> None:
    """Идемпотентное закрытие; поля квитирования не перезаписываются (§8)."""
    session.execute(
        text(
            """
            UPDATE telemetry.threshold_events SET
                closed_at = :closed_at,
                exceed_seconds = :exceed,
                extremum_min = COALESCE(:ex_min, extremum_min),
                extremum_max = COALESCE(:ex_max, extremum_max),
                last_ts = :last_ts
            WHERE id = :eid AND closed_at IS NULL
            """
        ),
        {
            "closed_at": transition.at,
            "exceed": transition.exceed_seconds,
            "ex_min": transition.extremum_min,
            "ex_max": transition.extremum_max,
            "last_ts": transition.at,
            "eid": transition.event_id,
        },
    )


def _refresh_open_event(session: Session, state) -> None:
    """Актуализация снимка открытого события после пачки: экстремумы,
    накопленная длительность, последняя точка (дашборд/XLSX, §11)."""
    session.execute(
        text(
            """
            UPDATE telemetry.threshold_events SET
                exceed_seconds = :exceed,
                extremum_min = COALESCE(:ex_min, extremum_min),
                extremum_max = COALESCE(:ex_max, extremum_max),
                last_ts = :last_ts,
                last_value = :last_v
            WHERE id = :eid AND closed_at IS NULL
            """
        ),
        {
            "exceed": state.exceed_seconds,
            "ex_min": state.extremum_min,
            "ex_max": state.extremum_max,
            "last_ts": state.last_ts,
            "last_v": state.last_value,
            "eid": state.event_id,
        },
    )


def close_open_events(
    session: Session, org_id: str, station_id: str, reason: str, closed_by: str | None
) -> int:
    """Закрытие открытых событий станции с причиной (отключение станции,
    замена/удаление правил). Квитирование не затрагивается."""
    result = session.execute(
        text(
            """
            UPDATE telemetry.threshold_events SET
                closed_at = now(), close_reason = :reason, closed_by = :by
            WHERE station_id = :sid AND org_id = :org AND closed_at IS NULL
            """
        ),
        {"reason": reason, "by": closed_by, "sid": station_id, "org": org_id},
    )
    session.execute(
        text(
            """
            UPDATE telemetry.rule_state rs SET
                in_episode = false, event_id = NULL, run_started_at = NULL,
                exceed_seconds = 0, extremum_min = NULL, extremum_max = NULL,
                pending_close_since = NULL, updated_at = now()
            WHERE rs.station_id = :sid
            """
        ),
        {"sid": station_id},
    )
    return result.rowcount


def replace_rules_bulk(
    session: Session,
    org_id: str,
    station_id: str,
    rules: list[dict],
) -> int:
    """Идемпотентная замена правил станции (контракт §10.3): открытые события
    закрываются с причиной, старые правила и состояния удаляются, вставляются
    новые. Возвращает число вставленных правил."""
    from common.errors import ApiError

    allowed_ops = {"between", "lte", "gte"}
    for rule in rules:
        if rule.get("op") not in allowed_ops:
            raise ApiError(422, "bad_rule", f"Недопустимый op: {rule.get('op')}")
        if rule["op"] == "between" and (
            rule.get("value_low") is None or rule.get("value_high") is None
        ):
            raise ApiError(422, "bad_rule", "op=between требует value_low и value_high")
        if rule["op"] == "lte" and rule.get("value_high") is None:
            raise ApiError(422, "bad_rule", "op=lte требует value_high")
        if rule["op"] == "gte" and rule.get("value_low") is None:
            raise ApiError(422, "bad_rule", "op=gte требует value_low")
        if not rule.get("param_code"):
            raise ApiError(422, "bad_rule", "Не указан param_code")

    close_open_events(
        session, org_id, station_id, "правила станции переопределены", None
    )
    session.execute(
        text("DELETE FROM telemetry.threshold_rules WHERE station_id = :sid"),
        {"sid": station_id},
    )
    inserted = 0
    for rule in rules:
        session.execute(
            text(
                """
                INSERT INTO telemetry.threshold_rules
                    (org_id, station_id, param_code, op, value_low, value_high,
                     duration_sec, hysteresis_pct, close_delay_sec, enabled)
                VALUES (:org, :sid, :code, :op, :low, :high,
                        :dur, :hyst, :close_delay, :enabled)
                """
            ),
            {
                "org": org_id,
                "sid": station_id,
                "code": rule["param_code"],
                "op": rule["op"],
                "low": rule.get("value_low"),
                "high": rule.get("value_high"),
                "dur": rule.get("duration_sec", 180),
                "hyst": rule.get("hysteresis_pct", 5.0),
                "close_delay": rule.get("close_delay_sec", 120),
                "enabled": rule.get("enabled", True),
            },
        )
        inserted += 1
    return inserted


def events_for_station(
    session: Session,
    station_id: str,
    t_from: datetime | None = None,
    t_to: datetime | None = None,
    status: str = "all",
    limit: int = 200,
) -> list[dict]:
    """События станции за окно: эпизод пересекает [from, to)."""
    query = "SELECT * FROM telemetry.threshold_events WHERE station_id = :sid"
    params: dict = {"sid": station_id}
    if status == "open":
        query += " AND closed_at IS NULL"
    elif status == "closed":
        query += " AND closed_at IS NOT NULL"
    if t_from is not None:
        query += " AND (closed_at IS NULL OR closed_at > :t_from)"
        params["t_from"] = t_from
    if t_to is not None:
        query += " AND opened_at < :t_to"
        params["t_to"] = t_to
    query += " ORDER BY opened_at DESC LIMIT :lim"
    params["lim"] = max(1, min(limit, 500))
    rows = session.execute(text(query), params).mappings().all()
    return [dict(r) for r in rows]


def open_events_count(session: Session) -> int:
    """Счётчик открытых событий организации (RLS-контекст уже выставлен)."""
    return int(
        session.execute(
            text("SELECT count(*) FROM telemetry.threshold_events WHERE closed_at IS NULL")
        ).scalar_one()
    )


def normative_band_label(low, high) -> str:
    if low is not None and high is not None:
        return f"{low:g}–{high:g}"
    if high is not None:
        return f"≤ {high:g}"
    return f"≥ {low:g}"


def uuid_or_none(value) -> str | None:
    return str(value) if value else None


def event_to_dict(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "station_id": str(row["station_id"]),
        "rule_id": str(row["rule_id"]) if row.get("rule_id") else None,
        "param_code": row["param_code"],
        "unit": row["unit"],
        "op": row["op"],
        "side": row["side"],
        "norm_low": row["norm_low"],
        "norm_high": row["norm_high"],
        "opened_at": row["opened_at"],
        "closed_at": row["closed_at"],
        "close_reason": row["close_reason"],
        "extremum_min": row["extremum_min"],
        "extremum_max": row["extremum_max"],
        "exceed_seconds": row["exceed_seconds"],
        "last_ts": row["last_ts"],
        "last_value": row["last_value"],
        "ack_by": uuid_or_none(row.get("ack_by")),
        "ack_at": row["ack_at"],
        "ack_note": row["ack_note"],
    }


def rule_to_dict(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "station_id": str(row["station_id"]),
        "param_code": row["param_code"],
        "op": row["op"],
        "value_low": row["value_low"],
        "value_high": row["value_high"],
        "duration_sec": row["duration_sec"],
        "hysteresis_pct": row["hysteresis_pct"],
        "close_delay_sec": row["close_delay_sec"],
        "enabled": row["enabled"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
