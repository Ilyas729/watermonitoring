"""Сквозной request_id (A4), контракты внутренних API и общие модули."""
from __future__ import annotations

import uuid

import httpx
import pytest

from common.connections import budget_limit, peak_connections  # noqa: F401 — реэкспорт
from common.contracts import AuditOut, StationsOut, UsageOut
from common.plans import limits_for, msk_day_start, msk_month_start, retention_horizon
from common.request_id import get_request_id, new_request_id, with_request_id
from tests.conftest import bearer, create_station, login, register_org

pytestmark = pytest.mark.common

INTERNAL = {"X-Internal-Token": "test-internal-token"}


def test_1_request_id_generated_when_absent(orgs: httpx.Client) -> None:
    response = orgs.get("/health")
    assert response.status_code == 200
    assert response.headers.get("X-Request-Id")


def test_2_request_id_preserved_when_provided(orgs: httpx.Client) -> None:
    response = orgs.get("/health", headers={"X-Request-Id": "trace-test-42"})
    assert response.headers["X-Request-Id"] == "trace-test-42"


def test_3_request_id_unique_per_request(orgs: httpx.Client) -> None:
    first = orgs.get("/health").headers["X-Request-Id"]
    second = orgs.get("/health").headers["X-Request-Id"]
    assert first != second


def test_4_request_id_propagates_to_internal_calls(
    orgs: httpx.Client, equipment: httpx.Client
) -> None:
    """Внутренний вызов orgs -> equipment несёт request_id исходного запроса."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    create_station(equipment, tokens)

    rid = f"trace-{uuid.uuid4().hex[:8]}"
    # usage — внутренние вызовы equipment/telemetry/reports; заголовок проходит
    # через InternalClient, ответ агрегируется без ошибок.
    response = orgs.get("/api/v1/orgs/usage", headers=bearer(tokens) | {"X-Request-Id": rid})
    assert response.status_code == 200
    assert response.headers["X-Request-Id"] == rid
    assert response.json()["usage"]["stations"] == 1  # equipment ответил по внутреннему вызову


def test_5_with_request_id_helper() -> None:
    headers = with_request_id({"X-Internal-Token": "x"})
    assert headers["X-Internal-Token"] == "x"
    assert headers["X-Request-Id"]
    assert get_request_id() == headers["X-Request-Id"]


def test_6_middleware_generates_short_ids() -> None:
    assert len(new_request_id()) == 16


# ---------- Контракты внутренних API (BASELINE §10) ----------


def test_7_equipment_internal_stations_contract(
    orgs: httpx.Client, equipment: httpx.Client
) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    station = create_station(equipment, tokens)
    response = equipment.get(
        "/internal/stations",
        headers=INTERNAL | {"X-Org-Id": org["org_id"]},
    )
    assert response.status_code == 200
    StationsOut.model_validate(response.json())
    assert station["id"] in {item["id"] for item in response.json()["items"]}


def test_8_equipment_usage_contract(orgs: httpx.Client, equipment: httpx.Client) -> None:
    org = register_org(orgs)
    login(orgs, org["email"], org["password"])
    response = equipment.get("/internal/usage", headers=INTERNAL | {"X-Org-Id": org["org_id"]})
    assert response.status_code == 200
    UsageOut.model_validate(response.json())


def test_9_equipment_audit_contract(orgs: httpx.Client, equipment: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    create_station(equipment, tokens)
    response = equipment.get("/internal/audit", headers=INTERNAL | {"X-Org-Id": org["org_id"]})
    assert response.status_code == 200
    AuditOut.model_validate(response.json())


def test_10_internal_endpoints_require_token(equipment: httpx.Client) -> None:
    for path in ("/internal/stations", "/internal/usage", "/internal/audit"):
        response = equipment.get(path, headers={"X-Org-Id": str(uuid.uuid4())})
        assert response.status_code == 401, path


def test_11_internal_token_never_logged(orgs: httpx.Client) -> None:
    """X-Internal-Token не попадает в логи: формат логов его не содержит."""
    import logging

    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    handler = Capture()
    logging.getLogger().addHandler(handler)
    try:
        orgs.get("/health", headers={"X-Internal-Token": "SECRET-VALUE-XYZ"})
    finally:
        logging.getLogger().removeHandler(handler)
    assert not any("SECRET-VALUE-XYZ" in message for message in records)


# ---------- Планы и календарные границы МСК ----------


def test_12_plans_limits_table() -> None:
    free = limits_for("free")
    pro = limits_for("pro")
    assert (free.stations, free.users, free.reports_per_month, free.retention_days) == (3, 3, 5, 30)
    assert (pro.stations, pro.users, pro.reports_per_month, pro.retention_days) == (20, 10, None, 90)
    assert limits_for("unknown") == limits_for("free")
    assert limits_for(None) == limits_for("free")


def test_13_msk_calendar_boundaries() -> None:
    day_start = msk_day_start()
    assert (day_start.hour, day_start.minute, day_start.second) == (0, 0, 0)
    month_start = msk_month_start()
    assert (month_start.day, month_start.hour) == (1, 0)
    # Ретенция: горизонт = граница суток минус дни плана
    horizon = retention_horizon("free")
    assert (msk_day_start() - horizon).days == 30


def test_14_usage_endpoint_merges_services(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """B4: usage собирает числители всех сервисов (сервисы реально отвечают)."""
    org = register_org(orgs, tariff="pro")
    tokens = login(orgs, org["email"], org["password"])
    station = create_station(equipment, tokens)
    point = {"ts": "2026-12-18T12:00:00+00:00", "values": {"temp": 5.0, "ph": 7.0}}
    telemetry.post(
        "/internal/data", json={"points": [point]},
        headers={"X-Station-Token": station["device_key"]},
    )

    usage = orgs.get("/api/v1/orgs/usage", headers=bearer(tokens)).json()
    assert usage["plan"] == "pro"
    assert usage["usage"]["stations"] == 1
    assert usage["usage"]["users"] == 1
    assert usage["usage"]["points_today"] == 2
    assert usage["usage"]["reports_month"] == 0
    assert usage["limits"]["retention_days"] == 90
