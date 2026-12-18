"""Публичный API правил и событий телеметрии (BASELINE §8/§9, §12).

CRUD правил — с RBAC (operator и выше); чтение — любой член организации.
Квитирование и закрытие событий — operator+ (инвариант §19.5). Коррекция
принятого значения — по естественному ключу (station_id, ts, param_code),
причина обязательна, аудит в той же транзакции, события не переоцениваются
(§8, инвариант §19.10). Справочник нормативов — GET /api/v1/data/normatives.
"""
from __future__ import annotations

import uuid as uuid_mod

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from common.errors import ApiError
from services.telemetry import audit, rules_service
from services.telemetry.deps import get_session, org_context, require_member, require_operator
from services.telemetry.schemas import (
    AckIn,
    CloseIn,
    CorrectionIn,
    CorrectionOut,
    EventOut,
    NormativeProfileOut,
    NormativeValueOut,
    RuleCreateIn,
    RuleOut,
    RuleUpdateIn,
)

router = APIRouter(prefix="/api/v1", tags=["Правила и события"])


def _station_params(request: Request, org_id: str, station_id: str) -> dict:
    """Станция и её параметры через equipment: чужая организация -> 404.
    Возвращает {station, params: {code: unit}}."""
    station = request.app.state.equipment.station(station_id, org_id)
    return {
        "station": station,
        "params": {p["code"]: p["unit"] for p in station.get("params", [])},
    }


# ---------- Справочник нормативов (§9) ----------


@router.get("/data/normatives", response_model=list[NormativeProfileOut])
def list_normatives(
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> list[NormativeProfileOut]:
    """Профили нормативов для предзаполнения порогов в мастере станции."""
    del principal  # доступен любому члену организации; каталог глобальный
    profiles = session.execute(
        text(
            "SELECT id, code, name, description FROM telemetry.normative_profiles "
            "ORDER BY code"
        )
    ).mappings().all()
    values = session.execute(
        text(
            "SELECT profile_id, param_code, unit, op, value_low, value_high, "
            "source, status, note FROM telemetry.normative_values "
            "ORDER BY profile_id, param_code"
        )
    ).mappings().all()
    by_profile: dict = {}
    for row in values:
        by_profile.setdefault(row.profile_id, []).append(
            NormativeValueOut(
                param_code=row.param_code, unit=row.unit, op=row.op,
                value_low=row.value_low, value_high=row.value_high,
                source=row.source, status=row.status, note=row.note,
            )
        )
    return [
        NormativeProfileOut(
            code=row.code, name=row.name, description=row.description,
            values=by_profile.get(row.id, []),
        )
        for row in profiles
    ]


# ---------- CRUD правил (operator+, §8/§10.3) ----------


@router.get("/telemetry/stations/{station_id}/rules", response_model=list[RuleOut])
def list_rules(
    station_id: uuid_mod.UUID,
    request: Request,
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> list[RuleOut]:
    org_context(session, principal)
    _station_params(request, principal.org_id, str(station_id))
    rows = session.execute(
        text(
            "SELECT * FROM telemetry.threshold_rules WHERE station_id = :sid "
            "ORDER BY param_code"
        ),
        {"sid": str(station_id)},
    ).mappings().all()
    return [RuleOut(**rules_service.rule_to_dict(dict(r))) for r in rows]


@router.post(
    "/telemetry/stations/{station_id}/rules", response_model=RuleOut, status_code=201
)
def create_rule(
    station_id: uuid_mod.UUID,
    payload: RuleCreateIn,
    request: Request,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> RuleOut:
    try:
        payload.checked()
    except ValueError as exc:
        raise ApiError(422, "bad_rule", str(exc)) from exc
    org_context(session, principal)
    params = _station_params(request, principal.org_id, str(station_id))["params"]
    if payload.param_code not in params:
        raise ApiError(
            422, "unknown_param", f"У станции нет параметра {payload.param_code}"
        )
    try:
        row = session.execute(
            text(
                """
                INSERT INTO telemetry.threshold_rules
                    (org_id, station_id, param_code, op, value_low, value_high,
                     duration_sec, hysteresis_pct, close_delay_sec, enabled)
                VALUES (:org, :sid, :code, :op, :low, :high,
                        :dur, :hyst, :close_delay, :enabled)
                RETURNING *
                """
            ),
            {
                "org": principal.org_id, "sid": str(station_id),
                "code": payload.param_code, "op": payload.op,
                "low": payload.value_low, "high": payload.value_high,
                "dur": payload.duration_sec, "hyst": payload.hysteresis_pct,
                "close_delay": payload.close_delay_sec, "enabled": payload.enabled,
            },
        ).mappings().one()
    except IntegrityError as exc:
        session.rollback()
        raise ApiError(
            409, "rule_exists", f"Правило для {payload.param_code} уже есть"
        ) from exc
    audit.record(
        session, principal.org_id, principal.user_id, "rule.create", "threshold_rule",
        str(row.id),
        {"station_id": str(station_id), "param_code": payload.param_code, "op": payload.op,
         "value_low": payload.value_low, "value_high": payload.value_high},
    )
    session.commit()
    return RuleOut(**rules_service.rule_to_dict(dict(row)))


@router.patch(
    "/telemetry/stations/{station_id}/rules/{rule_id}", response_model=RuleOut
)
def update_rule(
    station_id: uuid_mod.UUID,
    rule_id: uuid_mod.UUID,
    payload: RuleUpdateIn,
    request: Request,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> RuleOut:
    org_context(session, principal)
    _station_params(request, principal.org_id, str(station_id))
    current = session.execute(
        text(
            "SELECT * FROM telemetry.threshold_rules "
            "WHERE id = :rid AND station_id = :sid"
        ),
        {"rid": str(rule_id), "sid": str(station_id)},
    ).mappings().first()
    if current is None:
        raise ApiError(404, "rule_not_found", "Правило не найдено")

    merged = {
        "op": payload.op or current.op,
        "value_low": payload.value_low if payload.value_low is not None else current.value_low,
        "value_high": payload.value_high if payload.value_high is not None else current.value_high,
    }
    if merged["op"] == "between" and (merged["value_low"] is None or merged["value_high"] is None):
        raise ApiError(422, "bad_rule", "op=between требует value_low и value_high")
    if merged["op"] == "lte" and merged["value_high"] is None:
        raise ApiError(422, "bad_rule", "op=lte требует value_high")
    if merged["op"] == "gte" and merged["value_low"] is None:
        raise ApiError(422, "bad_rule", "op=gte требует value_low")

    sets = ["op = :op", "value_low = :low", "value_high = :high", "updated_at = now()"]
    params: dict = {
        "rid": str(rule_id), "op": merged["op"],
        "low": merged["value_low"], "high": merged["value_high"],
    }
    if payload.duration_sec is not None:
        sets.append("duration_sec = :dur")
        params["dur"] = payload.duration_sec
    if payload.hysteresis_pct is not None:
        sets.append("hysteresis_pct = :hyst")
        params["hyst"] = payload.hysteresis_pct
    if payload.close_delay_sec is not None:
        sets.append("close_delay_sec = :close_delay")
        params["close_delay"] = payload.close_delay_sec
    if payload.enabled is not None:
        sets.append("enabled = :enabled")
        params["enabled"] = payload.enabled

    row = session.execute(
        text(f"UPDATE telemetry.threshold_rules SET {', '.join(sets)} "
             "WHERE id = :rid RETURNING *"),
        params,
    ).mappings().one()
    audit.record(
        session, principal.org_id, principal.user_id, "rule.update", "threshold_rule",
        str(rule_id),
        {"station_id": str(station_id), "fields": payload.model_dump(exclude_none=True)},
    )
    session.commit()
    return RuleOut(**rules_service.rule_to_dict(dict(row)))


@router.delete("/telemetry/stations/{station_id}/rules/{rule_id}", status_code=204)
def delete_rule(
    station_id: uuid_mod.UUID,
    rule_id: uuid_mod.UUID,
    request: Request,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> None:
    """Удаление правила: открытые события закрываются с причиной, история
    событий сохраняется (rule_id -> NULL, снимок остаётся в событии)."""
    org_context(session, principal)
    _station_params(request, principal.org_id, str(station_id))
    found = session.execute(
        text(
            "SELECT id FROM telemetry.threshold_rules WHERE id = :rid AND station_id = :sid"
        ),
        {"rid": str(rule_id), "sid": str(station_id)},
    ).first()
    if found is None:
        raise ApiError(404, "rule_not_found", "Правило не найдено")
    rules_service.close_open_events(
        session, principal.org_id, str(station_id),
        "правило удалено", principal.user_id,
    )
    session.execute(
        text("DELETE FROM telemetry.threshold_rules WHERE id = :rid"),
        {"rid": str(rule_id)},
    )
    audit.record(
        session, principal.org_id, principal.user_id, "rule.delete", "threshold_rule",
        str(rule_id), {"station_id": str(station_id)},
    )
    session.commit()


# ---------- События (§8) ----------


@router.get("/telemetry/stations/{station_id}/events", response_model=list[EventOut])
def station_events(
    station_id: uuid_mod.UUID,
    request: Request,
    status: str = "all",
    limit: int = 200,
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> list[EventOut]:
    org_context(session, principal)
    _station_params(request, principal.org_id, str(station_id))
    rows = rules_service.events_for_station(
        session, str(station_id), status=status, limit=limit
    )
    return [EventOut(**rules_service.event_to_dict(r)) for r in rows]


@router.get("/telemetry/events/open", response_model=list[EventOut])
def open_events(
    limit: int = 50,
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> list[EventOut]:
    """Открытые события организации — четвёртый компонент дашборда (§5)."""
    org_context(session, principal)
    rows = session.execute(
        text(
            "SELECT * FROM telemetry.threshold_events WHERE closed_at IS NULL "
            "ORDER BY opened_at DESC LIMIT :lim"
        ),
        {"lim": max(1, min(limit, 200))},
    ).mappings().all()
    return [EventOut(**rules_service.event_to_dict(dict(r))) for r in rows]


def _load_event(session: Session, org_id: str, event_id: str) -> dict:
    row = session.execute(
        text("SELECT * FROM telemetry.threshold_events WHERE id = :eid"),
        {"eid": event_id},
    ).mappings().first()
    if row is None:
        raise ApiError(404, "event_not_found", "Событие не найдено")
    del org_id  # RLS уже ограничил выборку организацией контекста
    return dict(row)


@router.post("/telemetry/events/{event_id}/ack", response_model=EventOut)
def ack_event(
    event_id: uuid_mod.UUID,
    payload: AckIn,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> EventOut:
    """Квитирование события: роль operator и выше (инвариант §19.5)."""
    org_context(session, principal)
    event = _load_event(session, principal.org_id, str(event_id))
    if event["ack_by"] is not None:
        raise ApiError(409, "already_acked", "Событие уже заквитировано")
    row = session.execute(
        text(
            "UPDATE telemetry.threshold_events SET ack_by = :by, ack_at = now(), "
            "ack_note = :note WHERE id = :eid AND ack_by IS NULL RETURNING *"
        ),
        {"by": principal.user_id, "note": payload.note, "eid": str(event_id)},
    ).mappings().one()
    audit.record(
        session, principal.org_id, principal.user_id, "event.ack", "threshold_event",
        str(event_id), {"station_id": str(event["station_id"]),
                        "param_code": event["param_code"], "note": payload.note},
    )
    session.commit()
    return EventOut(**rules_service.event_to_dict(dict(row)))


@router.post("/telemetry/events/{event_id}/close", response_model=EventOut)
def close_event(
    event_id: uuid_mod.UUID,
    payload: CloseIn,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> EventOut:
    """Закрытие события оператором с обязательной причиной (§8: например,
    «ложное срабатывание: дрейф датчика»). Поля квитирования не затрагиваются."""
    org_context(session, principal)
    event = _load_event(session, principal.org_id, str(event_id))
    if event["closed_at"] is not None:
        raise ApiError(409, "already_closed", "Событие уже закрыто")
    row = session.execute(
        text(
            "UPDATE telemetry.threshold_events SET closed_at = now(), "
            "close_reason = :reason, closed_by = :by "
            "WHERE id = :eid AND closed_at IS NULL RETURNING *"
        ),
        {"reason": payload.reason, "by": principal.user_id, "eid": str(event_id)},
    ).mappings().one()
    session.execute(
        text(
            "UPDATE telemetry.rule_state SET in_episode = false, event_id = NULL, "
            "run_started_at = NULL, exceed_seconds = 0, extremum_min = NULL, "
            "extremum_max = NULL, pending_close_since = NULL, updated_at = now() "
            "WHERE event_id = :eid"
        ),
        {"eid": str(event_id)},
    )
    audit.record(
        session, principal.org_id, principal.user_id, "event.close", "threshold_event",
        str(event_id),
        {"station_id": str(event["station_id"]), "param_code": event["param_code"],
         "reason": payload.reason},
    )
    session.commit()
    return EventOut(**rules_service.event_to_dict(dict(row)))


# ---------- Коррекция принятого значения (§8) ----------


@router.post("/telemetry/points/correct", response_model=CorrectionOut)
def correct_point(
    payload: CorrectionIn,
    request: Request,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> CorrectionOut:
    """Коррекция по естественному ключу (station_id, ts, param_code).

    Меняются value и/или quality (ok <-> out_of_range); ts, station_id,
    param_code и source неизменяемы. Причина обязательна; аудит — в той же
    транзакции. События НЕ переоцениваются (инвариант §19.10): событие
    порождается только при приёме, журнал хранит собственный снимок.
    """
    if payload.value is None and payload.quality is None:
        raise ApiError(
            422, "nothing_to_correct", "Укажите новое value и/или quality"
        )
    org_context(session, principal)
    params = _station_params(request, principal.org_id, str(payload.station_id))["params"]
    if payload.param_code not in params:
        raise ApiError(
            422, "unknown_param", f"У станции нет параметра {payload.param_code}"
        )
    resolved = request.app.state.equipment.station(str(payload.station_id), principal.org_id)
    pid = next(
        (p["id"] for p in resolved.get("params", []) if p["code"] == payload.param_code),
        None,
    )
    if pid is None:
        raise ApiError(422, "unknown_param", "Параметр не найден")

    current = session.execute(
        text(
            "SELECT value, quality FROM telemetry.points "
            "WHERE parameter_id = :pid AND ts = :ts"
        ),
        {"pid": pid, "ts": payload.ts},
    ).mappings().first()
    if current is None:
        raise ApiError(404, "point_not_found", "Точка не найдена")

    new_value = payload.value if payload.value is not None else current.value
    new_quality = payload.quality or current.quality
    session.execute(
        text(
            "UPDATE telemetry.points SET value = :v, quality = :q "
            "WHERE parameter_id = :pid AND ts = :ts"
        ),
        {"v": new_value, "q": new_quality, "pid": pid, "ts": payload.ts},
    )
    audit.record(
        session, principal.org_id, principal.user_id, "value.correct", "point",
        f"{payload.station_id}/{payload.param_code}/{payload.ts.isoformat()}",
        {
            "station_id": str(payload.station_id),
            "param_code": payload.param_code,
            "ts": payload.ts.isoformat(),
            "old_value": current.value,
            "old_quality": current.quality,
            "new_value": new_value,
            "new_quality": new_quality,
            "reason": payload.reason,
        },
    )
    session.commit()
    return CorrectionOut(
        station_id=payload.station_id,
        param_code=payload.param_code,
        ts=payload.ts,
        value=new_value,
        quality=new_quality,
    )
