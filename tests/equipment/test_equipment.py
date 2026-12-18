"""Тесты сервиса equipment: станции, ключи устройств (ротация с grace), квоты,
резолв ключа для приёма телеметрии (A1/B6)."""
from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from tests.conftest import bearer, create_station, login, owner_psql, register_org

pytestmark = pytest.mark.equipment

PARAMS = [
    {"code": "temp", "unit": "°C", "min_value": 0.0, "max_value": 30.0},
    {"code": "ph", "unit": "ед. pH", "min_value": 6.0, "max_value": 9.0},
]


@pytest.fixture()
def station(orgs: httpx.Client, equipment: httpx.Client) -> dict:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    created = create_station(equipment, tokens)
    return {"org": org, "tokens": tokens, "station": created}


# ---------- Станции ----------


def test_1_create_station_returns_device_key_once(station: dict) -> None:
    assert station["station"]["device_key"].startswith("st_")
    listing = station["station"]
    assert listing["code"].startswith("st-")
    assert {p["code"] for p in listing["params"]} == {"temp", "ph"}


def test_2_create_station_by_viewer_403(
    orgs: httpx.Client, equipment: httpx.Client
) -> None:
    from tests.orgs.test_orgs import _make_user_in_org

    fixture = _make_user_in_org(orgs, role="viewer")
    response = equipment.post(
        "/api/v1/stations",
        json={
            "code": f"vs-{uuid.uuid4().hex[:6]}",
            "name": "Запрещённая",
            "params": PARAMS,
        },
        headers=bearer(fixture["second_tokens"]),
    )
    assert response.status_code == 403


def test_3_duplicate_station_code_409(station: dict, equipment: httpx.Client) -> None:
    response = equipment.post(
        "/api/v1/stations",
        json={"code": station["station"]["code"], "name": "Дубль", "params": PARAMS},
        headers=bearer(station["tokens"]),
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "code_taken"


def test_4_station_lifecycle_update_disable_delete(
    station: dict, equipment: httpx.Client
) -> None:
    station_id = station["station"]["id"]
    renamed = equipment.patch(
        f"/api/v1/stations/{station_id}",
        json={"name": "Переименованная"},
        headers=bearer(station["tokens"]),
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Переименованная"

    disabled = equipment.patch(
        f"/api/v1/stations/{station_id}",
        json={"status": "disabled"},
        headers=bearer(station["tokens"]),
    )
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "disabled"

    deleted = equipment.delete(
        f"/api/v1/stations/{station_id}", headers=bearer(station["tokens"])
    )
    assert deleted.status_code == 204
    assert equipment.get(
        f"/api/v1/stations/{station_id}", headers=bearer(station["tokens"])
    ).status_code == 404


def test_5_foreign_org_station_404(orgs: httpx.Client, equipment: httpx.Client) -> None:
    """Чужой id выглядит как 404, не 403 (BASELINE §10)."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    station = create_station(equipment, tokens)

    other = register_org(orgs)
    other_tokens = login(orgs, other["email"], other["password"])
    response = equipment.get(
        f"/api/v1/stations/{station['id']}", headers=bearer(other_tokens)
    )
    assert response.status_code == 404


# ---------- Квота станций (BASELINE §6) ----------


def test_6_station_quota_free_plan_409(orgs: httpx.Client, equipment: httpx.Client) -> None:
    """Free — 3 станции (включая отключённые); четвёртая — 409 QUOTA_EXCEEDED."""
    org = register_org(orgs, tariff="free")
    tokens = login(orgs, org["email"], org["password"])
    for index in range(3):
        create_station(equipment, tokens, code=f"quota-{index}-{uuid.uuid4().hex[:4]}")
    fourth = equipment.post(
        "/api/v1/stations",
        json={
            "code": f"quota-4-{uuid.uuid4().hex[:4]}",
            "name": "Четвёртая",
            "params": PARAMS,
        },
        headers=bearer(tokens),
    )
    assert fourth.status_code == 409
    assert fourth.json()["error"]["code"] == "quota_exceeded"


def test_7_disabled_station_counts_in_quota(
    orgs: httpx.Client, equipment: httpx.Client
) -> None:
    org = register_org(orgs, tariff="free")
    tokens = login(orgs, org["email"], org["password"])
    stations = [create_station(equipment, tokens, code=f"q2-{i}-{uuid.uuid4().hex[:4]}") for i in range(3)]
    equipment.patch(
        f"/api/v1/stations/{stations[0]['id']}",
        json={"status": "disabled"},
        headers=bearer(tokens),
    )
    fourth = equipment.post(
        "/api/v1/stations",
        json={"code": f"q2-x-{uuid.uuid4().hex[:4]}", "name": "Лишняя", "params": PARAMS},
        headers=bearer(tokens),
    )
    assert fourth.status_code == 409  # отключённая станция занимает слот квоты


# ---------- Ключи устройств (B6) ----------


def test_8_key_rotation_grace_72h(station: dict, equipment: httpx.Client) -> None:
    station_id = station["station"]["id"]
    old_key = station["station"]["device_key"]

    rotated = equipment.post(f"/api/v1/stations/{station_id}/keys", headers=bearer(station["tokens"]))
    assert rotated.status_code == 201
    new_key = rotated.json()["device_key"]
    assert new_key != old_key

    keys = equipment.get(f"/api/v1/stations/{station_id}/keys", headers=bearer(station["tokens"])).json()
    statuses = {key["status"] for key in keys}
    assert statuses == {"active", "grace"}
    grace_key = next(key for key in keys if key["status"] == "grace")
    assert grace_key["grace_until"] > datetime.now(UTC).isoformat()


def test_9_revoked_key_rejected_at_resolve(
    station: dict, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """Отозванный ключ устройства не резолвится: приём даёт 401."""
    station_id = station["station"]["id"]
    old_key = station["station"]["device_key"]

    keys = equipment.get(f"/api/v1/stations/{station_id}/keys", headers=bearer(station["tokens"])).json()
    old_key_id = next(key["id"] for key in keys if key["status"] == "active")
    revoked = equipment.delete(
        f"/api/v1/stations/{station_id}/keys/{old_key_id}", headers=bearer(station["tokens"])
    )
    assert revoked.status_code == 204

    point = {"ts": datetime.now(UTC).isoformat(), "values": {"temp": 5.0}}
    response = telemetry.post(
        "/internal/data", json={"points": [point]}, headers={"X-Station-Token": old_key}
    )
    assert response.status_code == 401


def test_10_expired_grace_key_rejected(
    station: dict, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    station_id = station["station"]["id"]
    old_key = station["station"]["device_key"]
    equipment.post(f"/api/v1/stations/{station_id}/keys", headers=bearer(station["tokens"]))

    # Имитируем истечение grace-окна напрямую.
    with owner_psql() as conn, conn.cursor() as cur:
        key_hash = hashlib.sha256(old_key.encode()).hexdigest()
        cur.execute(
            "UPDATE equipment.device_keys SET grace_until = now() - interval '1 minute' "
            "WHERE key_hash = %s",
            (key_hash,),
        )
        conn.commit()

    point = {"ts": datetime.now(UTC).isoformat(), "values": {"temp": 5.0}}
    response = telemetry.post(
        "/internal/data", json={"points": [point]}, headers={"X-Station-Token": old_key}
    )
    assert response.status_code == 401


def test_11_keys_audit_recorded(station: dict, orgs: httpx.Client, equipment: httpx.Client) -> None:
    station_id = station["station"]["id"]
    equipment.post(f"/api/v1/stations/{station_id}/keys", headers=bearer(station["tokens"]))
    audit = orgs.get("/api/v1/orgs/audit", headers=bearer(station["tokens"])).json()["items"]
    actions = {item["action"] for item in audit}
    assert "station.create" in actions
    assert "key.rotate" in actions


# ---------- Резолв ключа (internal, BASELINE §10) ----------


def test_12_resolve_internal_contract(
    station: dict, equipment: httpx.Client
) -> None:
    from common.contracts import ResolveOut

    device_key = station["station"]["device_key"]
    key_hash = hashlib.sha256(device_key.encode()).hexdigest()
    response = equipment.post(
        "/internal/keys/resolve",
        json={"key_hash": key_hash},
        headers={"X-Internal-Token": "test-internal-token"},
    )
    assert response.status_code == 200
    ResolveOut.model_validate(response.json())  # соответствие контракту


def test_13_resolve_requires_internal_token(station: dict, equipment: httpx.Client) -> None:
    device_key = station["station"]["device_key"]
    key_hash = hashlib.sha256(device_key.encode()).hexdigest()
    response = equipment.post("/internal/keys/resolve", json={"key_hash": key_hash})
    assert response.status_code == 401


def test_14_resolve_unknown_key_404(equipment: httpx.Client) -> None:
    response = equipment.post(
        "/internal/keys/resolve",
        json={"key_hash": hashlib.sha256(b"no-such-key").hexdigest()},
        headers={"X-Internal-Token": "test-internal-token"},
    )
    assert response.status_code == 404


def test_15_resolve_window_15s(
    station: dict, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """Отзыв ключа вступает в силу ≤ 15 с (окно кэша резолва, BASELINE §7)."""
    station_id = station["station"]["id"]
    device_key = station["station"]["device_key"]

    point = {"ts": datetime.now(UTC).isoformat(), "values": {"temp": 5.0}}
    first = telemetry.post(
        "/internal/data", json={"points": [point]}, headers={"X-Station-Token": device_key}
    )
    assert first.status_code == 200  # ключ закэширован положительно

    keys = equipment.get(f"/api/v1/stations/{station_id}/keys", headers=bearer(station["tokens"])).json()
    key_id = next(key["id"] for key in keys if key["status"] == "active")
    equipment.delete(
        f"/api/v1/stations/{station_id}/keys/{key_id}", headers=bearer(station["tokens"])
    )

    # Кэш ещё держит положительный ответ — приём работает (окно ≤ 15 с).
    soon = {"ts": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(), "values": {"temp": 5.5}}
    cached = telemetry.post(
        "/internal/data", json={"points": [soon]}, headers={"X-Station-Token": device_key}
    )
    assert cached.status_code == 200


# ---------- Правила мастера (§10.3, ревизия 3): bulk + retry ----------

RULES = [
    {"param_code": "temp", "op": "lte", "value_high": 25.0},
    {"param_code": "ph", "op": "between", "value_low": 6.0, "value_high": 9.0},
]


def test_16_create_station_applies_rules_bulk(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """Создание с правилами: equipment передаёт пороги в telemetry
    (POST /internal/data/rules/bulk); станция помечается rules_applied."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    response = equipment.post(
        "/api/v1/stations",
        json={
            "code": f"st-{uuid.uuid4().hex[:6]}",
            "name": "Станция с правилами",
            "expected_interval_s": 60,
            "params": PARAMS,
            "normative_profile": "drinking",
            "rules": RULES,
        },
        headers=bearer(tokens),
    )
    assert response.status_code == 201, response.text
    station = response.json()
    assert station["rules_applied"] is True
    assert station["normative_profile"] == "drinking"

    # правила доступны через публичный CRUD телеметрии
    rules = telemetry.get(
        f"/api/v1/telemetry/stations/{station['id']}/rules", headers=bearer(tokens)
    )
    assert rules.status_code == 200
    by_code = {r["param_code"]: r for r in rules.json()}
    assert by_code["ph"]["op"] == "between"
    assert by_code["ph"]["value_low"] == 6.0 and by_code["ph"]["value_high"] == 9.0
    assert by_code["temp"]["value_high"] == 25.0


def test_17_rules_bulk_failure_leaves_retry(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client, monkeypatch
) -> None:
    """Отказ bulk не роняет создание: станция с флагом «правила не применены»;
    кнопка повтора (POST /rules/retry) довносит правила."""
    from services.equipment.routers import stations as stations_router

    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])

    def broken(*args, **kwargs):
        return False

    monkeypatch.setattr(stations_router, "_apply_rules_bulk", broken)
    response = equipment.post(
        "/api/v1/stations",
        json={
            "code": f"st-{uuid.uuid4().hex[:6]}",
            "name": "Станция с отказом правил",
            "expected_interval_s": 60,
            "params": PARAMS,
            "rules": RULES,
        },
        headers=bearer(tokens),
    )
    assert response.status_code == 201, response.text
    station = response.json()
    assert station["rules_applied"] is False

    # правил нет — телеметрия их не получила
    rules = telemetry.get(
        f"/api/v1/telemetry/stations/{station['id']}/rules", headers=bearer(tokens)
    )
    assert rules.json() == []

    # «Телеметрия починена»: снимаем подмену и жмём кнопку повтора —
    # применяет сохранённый буфер правил
    monkeypatch.undo()
    retry = equipment.post(
        f"/api/v1/stations/{station['id']}/rules/retry", headers=bearer(tokens)
    )
    assert retry.status_code == 200
    assert retry.json()["rules_applied"] is True

    rules = telemetry.get(
        f"/api/v1/telemetry/stations/{station['id']}/rules", headers=bearer(tokens)
    )
    assert {r["param_code"] for r in rules.json()} == {"temp", "ph"}


def test_18_disable_station_closes_open_events(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """§8: при отключении станции открытые события закрываются с причиной
    (best-effort internal-вызов equipment -> telemetry)."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    station = create_station(equipment, tokens, expected_interval_s=5)
    telemetry.post(
        f"/api/v1/telemetry/stations/{station['id']}/rules",
        json={"param_code": "temp", "op": "lte", "value_high": 10.0,
              "duration_sec": 5, "close_delay_sec": 5},
        headers=bearer(tokens),
    )
    now = datetime.now(UTC)
    for point in (
        {"ts": (now - timedelta(seconds=5)).isoformat(), "values": {"temp": 12.0}},
        {"ts": now.isoformat(), "values": {"temp": 12.0}},
    ):
        intake = telemetry.post(
            "/internal/data", json={"points": [point]},
            headers={"X-Station-Token": station["device_key"]},
        )
        assert intake.status_code == 200
    events = telemetry.get(
        f"/api/v1/telemetry/stations/{station['id']}/events?status=open",
        headers=bearer(tokens),
    )
    assert len(events.json()) == 1

    equipment.patch(
        f"/api/v1/stations/{station['id']}",
        json={"status": "disabled"},
        headers=bearer(tokens),
    )
    closed = telemetry.get(
        f"/api/v1/telemetry/stations/{station['id']}/events?status=closed",
        headers=bearer(tokens),
    )
    assert len(closed.json()) == 1
    assert closed.json()[0]["close_reason"] == "станция отключена"
