"""Управление станциями, их параметрами и ключами устройств (equipment, A1/B6).

Ключи устройств (BASELINE §4): хэш SHA-256 + префикс, статусы
active/grace/revoked. Ротация переводит действующий ключ в grace на 72 ч —
устройство успевает забрать новый ключ до истечения старого.

Правила (§10.3): при создании станции equipment передаёт пороги мастера в
telemetry (POST /internal/data/rules/bulk, идемпотентный replace). Отказ не
роняет создание: станция остаётся с флагом «правила не применены» и кнопкой
повтора (rules/retry); распределённая транзакция не вводится.
"""
from __future__ import annotations

import json
import secrets
import uuid as uuid_mod
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from common.database import set_rls
from common.errors import ApiError
from common.internal import InternalClient, OrgsClient
from common.plans import limits_for
from services.equipment import audit
from services.equipment.deps import get_session, org_context, require_member, require_operator
from services.equipment.schemas import (
    DeviceKeyOut,
    DeviceKeySecretOut,
    StationCreateIn,
    StationListItemOut,
    StationOut,
    StationSecretOut,
    StationUpdateIn,
)
from services.orgs.security import sha256_hex

router = APIRouter(prefix="/api/v1/stations", tags=["Станции"])

GRACE_HOURS = 72  # BASELINE §4: grace-окно ротации ключа


def _new_device_key() -> tuple[str, str, str]:
    """(ключ, префикс, sha256-хэш)."""
    key = "st_" + secrets.token_urlsafe(32)
    return key, key[:10], sha256_hex(key)


def _apply_rules_bulk(
    request: Request, org_id: str, station_id: str, rules: list[dict]
) -> bool:
    """Лучшее усилие: применить правила в telemetry (контракт §10.3).

    True — применены; False — telemetry недоступен/отказ (станция остаётся
    с флагом «правила не применены», повтор — POST .../rules/retry)."""
    settings = request.app.state.settings
    client = InternalClient(
        settings.telemetry_internal_url, settings.internal_token, org_id
    )
    try:
        client.post(
            "/internal/data/rules/bulk",
            {"station_id": station_id, "rules": rules},
        )
        return True
    except ApiError:
        return False


def _close_open_events(request: Request, org_id: str, station_id: str, reason: str) -> None:
    """Лучшее усилие: закрыть открытые события при отключении станции (§8).
    Отказ не блокирует отключение — повторная попытка произойдёт при
    следующем отключении, ручное закрытие доступно оператору."""
    settings = request.app.state.settings
    client = InternalClient(
        settings.telemetry_internal_url, settings.internal_token, org_id
    )
    try:
        client.post(
            "/internal/events/close-station",
            {"station_id": station_id, "reason": reason},
        )
    except ApiError:
        pass


def _station_quota_left(request: Request, session: Session, org_id: str) -> int | None:
    """Остаток квоты станций плана; None — orgs недоступен (квота не проверяется)."""
    settings = request.app.state.settings
    try:
        brief = OrgsClient(settings.orgs_internal_url, settings.internal_token).org_brief(org_id)
    except ApiError:
        return None
    if brief is None:
        return 0
    org_context_raw = session.execute(
        text("SELECT set_config('app.org_id', :o, true)"), {"o": org_id}
    )
    del org_context_raw
    # Квота считается по всем не удалённым станциям, включая отключённые (§6).
    total = session.execute(
        text("SELECT count(*) FROM equipment.stations WHERE deleted_at IS NULL")
    ).scalar_one()
    return limits_for(brief["tariff"]).stations - total


def _station_out(session: Session, station_id: str, org_id: str) -> StationOut:
    """Читает станцию в контексте RLS (org_id — из JWT, не из запроса)."""
    set_rls(session, **{"app.org_id": org_id})
    station = session.execute(
        text("SELECT * FROM equipment.stations WHERE id = :sid AND deleted_at IS NULL"),
        {"sid": station_id},
    ).mappings().first()
    if station is None:
        raise ApiError(404, "station_not_found", "Станция не найдена")
    params = session.execute(
        text(
            "SELECT code, unit, min_value, max_value FROM equipment.parameters "
            "WHERE station_id = :sid ORDER BY code"
        ),
        {"sid": station_id},
    ).mappings().all()
    return StationOut(
        id=station.id,
        code=station.code,
        name=station.name,
        status=station.status,
        expected_interval_s=station.expected_interval_s,
        created_at=station.created_at,
        disabled_at=station.disabled_at,
        params=[
            {"code": p.code, "unit": p.unit, "min_value": p.min_value, "max_value": p.max_value}
            for p in params
        ],
        normative_profile=station.normative_profile,
        rules_applied=station.rules_applied,
    )


@router.post("", response_model=StationSecretOut, status_code=201)
def create_station(
    payload: StationCreateIn,
    request: Request,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> StationSecretOut:
    org_context(session, principal)
    left = _station_quota_left(request, session, principal.org_id)
    if left is not None and left <= 0:
        raise ApiError(
            409, "quota_exceeded",
            "Лимит станций плана исчерпан — смените план на странице «План и потребление»",
        )
    rules_payload = [rule.model_dump() for rule in payload.rules]
    key, prefix, key_hash = _new_device_key()
    try:
        station = session.execute(
            text(
                "INSERT INTO equipment.stations "
                "(org_id, code, name, expected_interval_s, normative_profile, "
                " rules_applied, pending_rules) "
                "VALUES (:org_id, :code, :name, :interval, :profile, :applied, CAST(:pending AS jsonb)) "
                "RETURNING id"
            ),
            {
                "org_id": principal.org_id,
                "code": payload.code,
                "name": payload.name,
                "interval": payload.expected_interval_s,
                "profile": payload.normative_profile,
                "applied": not rules_payload,
                "pending": json.dumps(rules_payload) if rules_payload else None,
            },
        ).mappings().one()
    except IntegrityError as exc:
        session.rollback()
        raise ApiError(409, "code_taken", "Станция с таким кодом уже есть в организации") from exc

    session.execute(
        text(
            "INSERT INTO equipment.device_keys (org_id, station_id, key_prefix, key_hash) "
            "VALUES (:org_id, :sid, :prefix, :key_hash)",
        ),
        {
            "org_id": principal.org_id,
            "sid": station.id,
            "prefix": prefix,
            "key_hash": key_hash,
        },
    )
    for param in payload.params:
        session.execute(
            text(
                "INSERT INTO equipment.parameters (org_id, station_id, code, unit, min_value, max_value) "
                "VALUES (:org_id, :sid, :code, :unit, :mn, :mx)"
            ),
            {
                "org_id": principal.org_id,
                "sid": station.id,
                "code": param.code,
                "unit": param.unit,
                "mn": param.min_value,
                "mx": param.max_value,
            },
        )
    audit.record(
        session, principal.org_id, principal.user_id, "station.create", "station", str(station.id),
        {"code": payload.code, "params": [p.code for p in payload.params],
         "normative_profile": payload.normative_profile,
         "rules": len(rules_payload)},
    )
    session.commit()

    # §10.3: применение правил — после фиксации станции (HTTP вне транзакции,
    # инвариант §19.9). Отказ не роняет создание: флаг rules_applied=false,
    # повтор — POST /api/v1/stations/{id}/rules/retry.
    if rules_payload:
        applied = _apply_rules_bulk(
            request, principal.org_id, str(station.id), rules_payload
        )
        set_rls(session, **{"app.org_id": principal.org_id})
        session.execute(
            text(
                "UPDATE equipment.stations SET rules_applied = :applied, "
                "pending_rules = CASE WHEN :applied THEN NULL ELSE pending_rules END "
                "WHERE id = :sid"
            ),
            {"applied": applied, "sid": str(station.id)},
        )
        session.commit()

    out = _station_out(session, str(station.id), principal.org_id)
    return StationSecretOut(**out.model_dump(), device_key=key)


@router.get("", response_model=list[StationListItemOut])
def list_stations(
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> list[StationListItemOut]:
    org_context(session, principal)
    rows = session.execute(
        text(
            "SELECT id, code, name, status, expected_interval_s, created_at "
            "FROM equipment.stations WHERE deleted_at IS NULL ORDER BY name"
        )
    ).mappings().all()
    return [
        StationListItemOut(
            id=r.id, code=r.code, name=r.name, status=r.status,
            expected_interval_s=r.expected_interval_s, created_at=r.created_at,
        )
        for r in rows
    ]


@router.get("/{station_id}", response_model=StationOut)
def get_station(
    station_id: uuid_mod.UUID,
    principal=Depends(require_member),
    session: Session = Depends(get_session),
) -> StationOut:
    org_context(session, principal)
    return _station_out(session, str(station_id), principal.org_id)


@router.patch("/{station_id}", response_model=StationOut)
def update_station(
    station_id: uuid_mod.UUID,
    payload: StationUpdateIn,
    request: Request,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> StationOut:
    org_context(session, principal)
    station = session.execute(
        text("SELECT * FROM equipment.stations WHERE id = :sid AND deleted_at IS NULL FOR UPDATE"),
        {"sid": str(station_id)},
    ).mappings().first()
    if station is None:
        raise ApiError(404, "station_not_found", "Станция не найдена")

    if payload.name is not None:
        session.execute(text("UPDATE equipment.stations SET name = :v WHERE id = :sid"),
                        {"v": payload.name, "sid": str(station_id)})
    if payload.expected_interval_s is not None:
        session.execute(
            text("UPDATE equipment.stations SET expected_interval_s = :v WHERE id = :sid"),
            {"v": payload.expected_interval_s, "sid": str(station_id)},
        )
    if payload.status is not None:
        disabled_at = "now()" if payload.status == "disabled" else "NULL"
        session.execute(
            text(
                "UPDATE equipment.stations SET status = :v, "
                f"disabled_at = {disabled_at} WHERE id = :sid"
            ),
            {"v": payload.status, "sid": str(station_id)},
        )
    audit.record(
        session, principal.org_id, principal.user_id, "station.update", "station", str(station_id),
        {"name": payload.name, "status": payload.status,
         "expected_interval_s": payload.expected_interval_s},
    )
    session.commit()

    # §8: при отключении станции открытые события закрываются с причиной
    # (лучшее усилие, вне транзакции отключения — §19.9).
    if payload.status == "disabled":
        _close_open_events(
            request, principal.org_id, str(station_id), "станция отключена"
        )
    return _station_out(session, str(station_id), principal.org_id)


@router.delete("/{station_id}", status_code=204)
def delete_station(
    station_id: uuid_mod.UUID,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> None:
    """Мягкое удаление: станция скрывается, данные сохраняются (RLS)."""
    org_context(session, principal)
    result = session.execute(
        text(
            "UPDATE equipment.stations SET deleted_at = now(), status = 'disabled' "
            "WHERE id = :sid AND deleted_at IS NULL"
        ),
        {"sid": str(station_id)},
    )
    if result.rowcount == 0:
        raise ApiError(404, "station_not_found", "Станция не найдена")
    audit.record(
        session, principal.org_id, principal.user_id, "station.delete", "station", str(station_id), {}
    )
    session.commit()


@router.post("/{station_id}/rules/retry", response_model=StationOut)
def retry_rules(
    station_id: uuid_mod.UUID,
    request: Request,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> StationOut:
    """Повтор применения правил мастера (§10.3: кнопка повтора при отказе)."""
    org_context(session, principal)
    station = session.execute(
        text(
            "SELECT id, rules_applied, pending_rules FROM equipment.stations "
            "WHERE id = :sid AND deleted_at IS NULL"
        ),
        {"sid": str(station_id)},
    ).mappings().first()
    if station is None:
        raise ApiError(404, "station_not_found", "Станция не найдена")
    if station.rules_applied or not station.pending_rules:
        return _station_out(session, str(station_id), principal.org_id)

    rules = station.pending_rules if isinstance(station.pending_rules, list) else []
    applied = _apply_rules_bulk(request, principal.org_id, str(station_id), rules)
    if applied:
        session.execute(
            text(
                "UPDATE equipment.stations SET rules_applied = true, pending_rules = NULL "
                "WHERE id = :sid"
            ),
            {"sid": str(station_id)},
        )
        audit.record(
            session, principal.org_id, principal.user_id, "station.rules_applied",
            "station", str(station_id), {"rules": len(rules)},
        )
        session.commit()
    return _station_out(session, str(station_id), principal.org_id)


# ---------- Ключи станции (B6, BASELINE §4/§12) ----------


@router.get("/{station_id}/keys", response_model=list[DeviceKeyOut])
def list_keys(
    station_id: uuid_mod.UUID,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> list[DeviceKeyOut]:
    org_context(session, principal)
    rows = session.execute(
        text(
            "SELECT id, key_prefix, status, created_at, grace_until, last_used_at, revoked_at "
            "FROM equipment.device_keys WHERE station_id = :sid ORDER BY created_at DESC"
        ),
        {"sid": str(station_id)},
    ).mappings().all()
    return [
        DeviceKeyOut(
            id=r.id, key_prefix=r.key_prefix, status=r.status, created_at=r.created_at,
            grace_until=r.grace_until, last_used_at=r.last_used_at, revoked_at=r.revoked_at,
        )
        for r in rows
    ]


@router.post("/{station_id}/keys", response_model=DeviceKeySecretOut, status_code=201)
def rotate_key(
    station_id: uuid_mod.UUID,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> DeviceKeySecretOut:
    """Ротация ключа: новый ключ становится active, действующий переходит
    в grace на 72 ч (устройство продолжает работать до конца окна)."""
    org_context(session, principal)
    station = session.execute(
        text("SELECT id FROM equipment.stations WHERE id = :sid AND deleted_at IS NULL"),
        {"sid": str(station_id)},
    ).first()
    if station is None:
        raise ApiError(404, "station_not_found", "Станция не найдена")

    grace_until = datetime.now(UTC) + timedelta(hours=GRACE_HOURS)
    session.execute(
        text(
            "UPDATE equipment.device_keys SET status = 'grace', grace_until = :gu "
            "WHERE station_id = :sid AND status = 'active'",
        ),
        {"gu": grace_until, "sid": str(station_id)},
    )
    key, prefix, key_hash = _new_device_key()
    row = session.execute(
        text(
            "INSERT INTO equipment.device_keys (org_id, station_id, key_prefix, key_hash) "
            "VALUES (:org_id, :sid, :prefix, :key_hash) "
            "RETURNING id, key_prefix, status, created_at, grace_until, last_used_at, revoked_at"
        ),
        {
            "org_id": principal.org_id,
            "sid": str(station_id),
            "prefix": prefix,
            "key_hash": key_hash,
        },
    ).mappings().one()
    audit.record(
        session, principal.org_id, principal.user_id, "key.rotate", "device_key", str(row.id),
        {"station_id": str(station_id), "grace_hours": GRACE_HOURS},
    )
    session.commit()
    return DeviceKeySecretOut(
        id=row.id, key_prefix=row.key_prefix, status=row.status, created_at=row.created_at,
        grace_until=row.grace_until, last_used_at=row.last_used_at, revoked_at=row.revoked_at,
        device_key=key,
    )


@router.delete("/{station_id}/keys/{key_id}", status_code=204)
def revoke_key(
    station_id: uuid_mod.UUID,
    key_id: uuid_mod.UUID,
    principal=Depends(require_operator),
    session: Session = Depends(get_session),
) -> None:
    org_context(session, principal)
    result = session.execute(
        text(
            "UPDATE equipment.device_keys SET status = 'revoked', revoked_at = now() "
            "WHERE id = :kid AND station_id = :sid AND status <> 'revoked'"
        ),
        {"kid": str(key_id), "sid": str(station_id)},
    )
    if result.rowcount == 0:
        raise ApiError(404, "key_not_found", "Ключ не найден или уже отозван")
    audit.record(
        session, principal.org_id, principal.user_id, "key.revoke", "device_key", str(key_id),
        {"station_id": str(station_id)},
    )
    session.commit()
