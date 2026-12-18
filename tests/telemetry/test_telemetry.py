"""Тесты сервиса телеметрии: приём (резолв через equipment, квоты 429),
ряды (лимит 2000/параметр, границы МСК), пропуски, полнота, SSE,
правила/события/коррекция (§8/§9, ревизия 3)."""
from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from tests.conftest import bearer, create_station, login, owner_psql, register_org

pytestmark = pytest.mark.telemetry

PARAMS = [
    {"code": "temp", "unit": "°C", "min_value": -5.0, "max_value": 40.0},
    {"code": "ph", "unit": "ед. pH", "min_value": 0.0, "max_value": 14.0},
]


@pytest.fixture()
def station_fixture(orgs: httpx.Client, equipment: httpx.Client) -> dict:
    """Организация + станция с двумя параметрами + ключ устройства."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    created = create_station(equipment, tokens)
    return {"org": org, "tokens": tokens, "station": created}


def _intake(telemetry: httpx.Client, device_key: str, points: list[dict]) -> httpx.Response:
    return telemetry.post(
        "/internal/data",
        json={"points": points},
        headers={"X-Station-Token": device_key},
    )


def _insert_points(station: dict, rows: list[tuple[str, datetime, float]]) -> None:
    """Прямая вставка точек от владельца (COPY-путь сида; RLS не применяется)."""
    with owner_psql() as conn, conn.cursor() as cur:
        for code, ts, value in rows:
            cur.execute(
                """
                INSERT INTO telemetry.points (org_id, parameter_id, ts, value, quality)
                SELECT %s, p.id, %s, %s, 'g'
                FROM equipment.parameters p
                WHERE p.station_id = %s AND p.code = %s
                ON CONFLICT (parameter_id, ts) DO NOTHING
                """,
                (station["org"]["org_id"], ts, value, station["station"]["id"], code),
            )
        conn.commit()


def _iso(moment: datetime) -> str:
    """ISO-формат с Z: '+' в query-строке превращается в пробел (RFC 3986)."""
    return moment.isoformat().replace("+00:00", "Z")


# ---------- Приём ----------


def test_1_intake_upserts_idempotent(station_fixture: dict, telemetry: httpx.Client) -> None:
    device_key = station_fixture["station"]["device_key"]
    point = {"ts": "2026-12-18T10:00:00+00:00", "values": {"temp": 12.5, "ph": 7.2}}
    first = _intake(telemetry, device_key, [point])
    assert first.status_code == 200
    assert first.json()["accepted"] == 2
    second = _intake(telemetry, device_key, [point])
    assert second.status_code == 200
    assert second.json()["accepted"] == 2  # идемпотентный upsert, не дубль

    series = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/series"
        "?t_from=2026-12-18T09:00:00Z&t_to=2026-12-18T11:00:00Z",
        headers=bearer(station_fixture["tokens"]),
    )
    temp = next(s for s in series.json()["series"] if s["code"] == "temp")
    assert len(temp["points"]) == 1


def test_2_intake_bad_token_401(telemetry: httpx.Client) -> None:
    point = {"ts": datetime.now(UTC).isoformat(), "values": {"temp": 1.0}}
    response = _intake(telemetry, "st_unknown", [point])
    assert response.status_code == 401


def test_3_intake_marks_out_of_range_suspect(
    station_fixture: dict, telemetry: httpx.Client
) -> None:
    device_key = station_fixture["station"]["device_key"]
    points = [
        {"ts": "2026-12-18T11:00:00+00:00", "values": {"temp": 12.0}},
        {"ts": "2026-12-18T11:01:00+00:00", "values": {"temp": 300.0}},  # вне физ. диапазона
    ]
    response = _intake(telemetry, device_key, points)
    assert response.status_code == 200
    with owner_psql() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT quality FROM telemetry.points p
            JOIN equipment.parameters pr ON pr.id = p.parameter_id
            WHERE pr.station_id = %s AND pr.code = 'temp' AND p.ts = %s
            """,
            (station_fixture["station"]["id"], points[1]["ts"]),
        )
        assert cur.fetchone()[0] == "s"


def test_4_intake_unknown_param_rejected(
    station_fixture: dict, telemetry: httpx.Client
) -> None:
    device_key = station_fixture["station"]["device_key"]
    response = _intake(
        telemetry, device_key,
        [{"ts": datetime.now(UTC).isoformat(), "values": {"nozzle": 1.0}}],
    )
    assert response.status_code == 200
    assert response.json()["rejected"][0]["reason"] == "unknown_param"


def test_5_intake_disabled_station_409(
    station_fixture: dict, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    device_key = station_fixture["station"]["device_key"]
    equipment.patch(
        f"/api/v1/stations/{station_fixture['station']['id']}",
        json={"status": "disabled"},
        headers=bearer(station_fixture["tokens"]),
    )
    point = {"ts": datetime.now(UTC).isoformat(), "values": {"temp": 5.0}}
    response = _intake(telemetry, device_key, [point])
    assert response.status_code == 409


# ---------- Квота сообщений (BASELINE §6: 429, дубликаты не расходуют) ----------


def test_6_message_quota_429_and_retry_after(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    org = register_org(orgs, tariff="free")  # 10 000 новых точек в сутки
    tokens = login(orgs, org["email"], org["password"])
    station = create_station(equipment, tokens)

    with owner_psql() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO telemetry.intake_batches
            (org_id, station_id, points, upserted, rejected, new_points, duration_ms)
            VALUES (%s, %s, 9998, 9998, 0, 9998, 5)
            """,
            (org["org_id"], station["id"]),
        )
        conn.commit()

    # 3 новых точки сверх остатка (2) — 429 с Retry-After.
    fresh = [
        {"ts": (datetime.now(UTC) + timedelta(minutes=i)).isoformat(), "values": {"temp": 1.0}}
        for i in range(3)
    ]
    response = _intake(telemetry, station["device_key"], fresh)
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "quota_messages"
    assert int(response.headers["Retry-After"]) > 0

    # Дубликаты существующих точек квоту не расходуют (BASELINE §6).
    _intake(telemetry, station["device_key"], fresh[:1])  # первая точка проходит (остаток 2)
    replay = _intake(telemetry, station["device_key"], fresh[:1])
    assert replay.status_code == 200


# ---------- Ряды ----------


def test_7_series_raw_under_limit(station_fixture: dict, telemetry: httpx.Client) -> None:
    now = datetime.now(UTC)
    rows = [
        ("temp", now - timedelta(minutes=10 - i), 10.0 + i) for i in range(10)
    ] + [("ph", now - timedelta(minutes=10 - i), 7.0) for i in range(10)]
    _insert_points(station_fixture, rows)
    response = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/series"
        f"?t_from={_iso(now - timedelta(hours=1))}&t_to={_iso(now)}",
        headers=bearer(station_fixture["tokens"]),
    )
    assert response.status_code == 200
    for item in response.json()["series"]:
        assert item["bucket_s"] == 0
        assert len(item["points"]) == 10


def test_8_series_buckets_over_limit(station_fixture: dict, telemetry: httpx.Client) -> None:
    now = datetime.now(UTC)
    start = now - timedelta(hours=2)
    rows = [
        ("temp", start + timedelta(seconds=i * 30), 10.0) for i in range(240 + 1)
    ]
    _insert_points(station_fixture, rows)
    response = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/series"
        f"?t_from={_iso(start)}&t_to={_iso(now)}&max_points=10",
        headers=bearer(station_fixture["tokens"]),
    )
    item = next(s for s in response.json()["series"] if s["code"] == "temp")
    assert item["bucket_s"] > 0
    assert len(item["points"]) <= 10


def test_9_series_cross_org_404(
    station_fixture: dict, orgs: httpx.Client, telemetry: httpx.Client
) -> None:
    other = register_org(orgs)
    other_tokens = login(orgs, other["email"], other["password"])
    now = datetime.now(UTC)
    response = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/series"
        f"?t_from={_iso(now - timedelta(hours=1))}&t_to={_iso(now)}",
        headers=bearer(other_tokens),
    )
    assert response.status_code == 404


def test_10_api_key_grants_read_access(
    station_fixture: dict, orgs: httpx.Client, telemetry: httpx.Client
) -> None:
    created = orgs.post(
        "/api/v1/orgs/api-keys", json={"name": "Внешняя система"}, headers=bearer(station_fixture["tokens"])
    ).json()
    now = datetime.now(UTC)
    response = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/series"
        f"?t_from={_iso(now - timedelta(hours=1))}&t_to={_iso(now)}",
        headers={"X-Api-Key": created["key"]},
    )
    assert response.status_code == 200


def test_11_series_right_border_exclusive(
    station_fixture: dict, telemetry: httpx.Client
) -> None:
    """J-18: окно [from, to) — точка на правой границе НЕ входит."""
    now = datetime.now(UTC)
    _insert_points(
        station_fixture,
        [("temp", now - timedelta(minutes=5), 1.0), ("temp", now, 2.0)],
    )
    response = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/series"
        f"?t_from={_iso(now - timedelta(hours=1))}&t_to={_iso(now)}",
        headers=bearer(station_fixture["tokens"]),
    )
    item = next(s for s in response.json()["series"] if s["code"] == "temp")
    stamps = [p["ts"] for p in item["points"]]
    assert any(p["v"] == 1.0 for p in item["points"])
    assert all(datetime.fromisoformat(p["ts"]) < now for p in item["points"]), stamps


def test_12_series_msk_day_buckets(station_fixture: dict, telemetry: httpx.Client) -> None:
    """Суточные бакеты выровнены по календарю МСК: сутки = 24 часовых бакета,
    переход 23:00->00:00 МСК не склеивает дни (BASELINE §5)."""
    from common.plans import MSK_OFFSET

    # Сутки МСК: 2026-12-17 00:00 МСК .. 2026-12-18 00:00 МСК
    msk_day_start_utc = datetime(2026, 12, 17, tzinfo=UTC) - MSK_OFFSET
    rows = []
    for hour in range(24):
        for minute in (30, 45):
            moment = msk_day_start_utc + timedelta(hours=hour, minutes=minute)
            rows.append(("temp", moment, float(hour)))
    _insert_points(station_fixture, rows)

    response = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/series"
        f"?t_from={_iso(msk_day_start_utc)}&t_to={_iso(msk_day_start_utc + timedelta(days=1))}"
        "&max_points=1",
        headers=bearer(station_fixture["tokens"]),
    )
    item = next(s for s in response.json()["series"] if s["code"] == "temp")
    assert item["bucket_s"] == 86400
    # Ровно один суточный бакет МСК: все 48 точек внутри него
    assert len(item["points"]) == 1
    assert item["points"][0]["n"] == 48

    # Часовая сетка: 24 бакета за сутки МСК (не 23 и не 25)
    response = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/series"
        f"?t_from={_iso(msk_day_start_utc)}&t_to={_iso(msk_day_start_utc + timedelta(days=1))}"
        "&max_points=24",
        headers=bearer(station_fixture["tokens"]),
    )
    item = next(s for s in response.json()["series"] if s["code"] == "temp")
    assert item["bucket_s"] == 3600
    assert len(item["points"]) == 24


# ---------- Ретенция: окно чтения не старше горизонта плана ----------


def test_13_series_beyond_retention_clamped_free(
    station_fixture: dict, telemetry: httpx.Client
) -> None:
    """Free: горизонт 30 суток — точки старше невидимы («нет данных», §6)."""
    now = datetime.now(UTC)
    _insert_points(
        station_fixture,
        [("temp", now - timedelta(days=45), 42.0), ("temp", now - timedelta(days=5), 17.0)],
    )
    response = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/series"
        f"?t_from={_iso(now - timedelta(days=60))}&t_to={_iso(now)}",
        headers=bearer(station_fixture["tokens"]),
    )
    item = next(s for s in response.json()["series"] if s["code"] == "temp")
    values = [p["v"] for p in item["points"]]
    assert 17.0 in values
    assert 42.0 not in values  # за горизонтом ретенции


# ---------- Пропуски и полнота ----------


def test_14_gaps_detected(station_fixture: dict, telemetry: httpx.Client) -> None:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    rows = [("temp", now - timedelta(hours=2), 1.0), ("temp", now - timedelta(minutes=10), 2.0)]
    _insert_points(station_fixture, rows)
    response = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/gaps"
        f"?t_from={_iso(now - timedelta(hours=3))}&t_to={_iso(now)}",
        headers=bearer(station_fixture["tokens"]),
    )
    item = next(g for g in response.json()["items"] if g["code"] == "temp")
    assert len(item["gaps"]) >= 1
    assert item["gaps"][0]["duration_s"] > 60 * 60


def test_15_completeness_active_window(station_fixture: dict, telemetry: httpx.Client) -> None:
    """Новая станция: полнота пропорциональна периоду жизни (BASELINE §16)."""
    now = datetime.now(UTC)
    created_at = station_fixture["station"]["created_at"]
    rows = [("temp", now - timedelta(minutes=30), 1.0), ("temp", now - timedelta(minutes=25), 2.0)]
    _insert_points(station_fixture, rows)
    response = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/completeness"
        f"?t_from={_iso(datetime.fromisoformat(created_at))}&t_to={_iso(now + timedelta(hours=1))}",
        headers=bearer(station_fixture["tokens"]),
    )
    body = response.json()
    assert datetime.fromisoformat(body["active_window"]["from"]) >= datetime.fromisoformat(created_at)
    item = next(c for c in body["items"] if c["code"] == "temp")
    assert item["expected"] > 0  # окно по фактическому периоду жизни


def test_16_completeness_degenerate_full_marked(
    station_fixture: dict, telemetry: httpx.Client
) -> None:
    now = datetime.now(UTC)
    # Точка догрузки в прошлом окне (станция создана позже — expected = 0).
    _insert_points(station_fixture, [("temp", now - timedelta(minutes=90), 1.0)])
    response = telemetry.get(
        f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/completeness"
        f"?t_from={_iso(now - timedelta(hours=2))}&t_to={_iso(now - timedelta(hours=1))}",
        headers=bearer(station_fixture["tokens"]),
    )
    item = next(c for c in response.json()["items"] if c["code"] == "temp")
    assert item["degenerate_full"] is True or item["completeness"] is None


# ---------- Сводка и активность ----------


def test_17_summary_cards(station_fixture: dict, telemetry: httpx.Client) -> None:
    now = datetime.now(UTC)
    _insert_points(
        station_fixture,
        [("temp", now - timedelta(minutes=5), 5.0), ("ph", now - timedelta(minutes=5), 7.0)],
    )
    response = telemetry.get(
        "/api/v1/telemetry/summary", headers=bearer(station_fixture["tokens"])
    )
    body = response.json()
    assert body["stations_total"] >= 1
    assert body["points_24h"] >= 2


def test_18_activity_endpoint(station_fixture: dict, telemetry: httpx.Client) -> None:
    now = datetime.now(UTC)
    _insert_points(station_fixture, [("temp", now - timedelta(minutes=1), 3.0)])
    response = telemetry.get(
        "/api/v1/telemetry/stations/activity", headers=bearer(station_fixture["tokens"])
    )
    items = {item["station_id"]: item for item in response.json()["items"]}
    target = items[station_fixture["station"]["id"]]
    assert target["points_24h"] >= 1
    assert target["last_point_at"] is not None


# ---------- Оператор платформы и SSE ----------


def test_19_operator_stats_access_control(
    station_fixture: dict, telemetry: httpx.Client, orgs: httpx.Client
) -> None:
    """Панель оператора доступна только платформенным операторам."""
    response = telemetry.get(
        "/api/v1/operator/stats", headers=bearer(station_fixture["tokens"])
    )
    assert response.status_code == 403

    from services.orgs.security import hash_password

    with owner_psql() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO orgs.users (email, password_hash, name, is_operator, email_verified_at) "
            "VALUES (%s, %s, %s, true, now())",
            ("op-tel@example.com", hash_password("Oper1234"), "Оператор Т"),
        )
        conn.commit()
    operator_tokens = login(orgs, "op-tel@example.com", "Oper1234")
    response = telemetry.get("/api/v1/operator/stats", headers=bearer(operator_tokens))
    assert response.status_code == 200
    assert len(response.json()["items"]) >= 1


def test_20_sse_stream_ticket_and_snapshot(
    station_fixture: dict, orgs: httpx.Client, telemetry: httpx.Client
) -> None:
    now = datetime.now(UTC)
    _insert_points(station_fixture, [("temp", now - timedelta(minutes=1), 21.5)])

    ticket = orgs.post(
        "/api/v1/auth/stream-ticket",
        json={"station_id": station_fixture["station"]["id"], "codes": ["temp"]},
        headers=bearer(station_fixture["tokens"]),
    )
    assert ticket.status_code == 200
    url = ticket.json()["url"]
    assert url.startswith("/api/v1/telemetry/stations/")

    with telemetry.stream("GET", url, timeout=10) as response:
        assert response.status_code == 200
        chunk = next(response.iter_lines())
        assert chunk.startswith("event:") or chunk.startswith(":")


def test_21_sse_isolation_between_orgs(
    station_fixture: dict, orgs: httpx.Client, telemetry: httpx.Client
) -> None:
    """Билет одной организации не читает поток чужой станции (BASELINE §3)."""
    other = register_org(orgs)
    other_tokens = login(orgs, other["email"], other["password"])
    ticket = orgs.post(
        "/api/v1/auth/stream-ticket",
        json={"station_id": station_fixture["station"]["id"]},
        headers=bearer(other_tokens),
    )
    assert ticket.status_code == 404  # чужая станция не видна


# ---------- Формы офсета в query-параметрах времени (§22, п. 27) ----------


def test_22_series_query_offset_forms(
    station_fixture: dict, telemetry: httpx.Client
) -> None:
    """+00:00 сырым '+' (доходит пробелом), %2B и Z дают одно окно.

    Ранее сырой '+' в query превращался в пробел и валился 422 — теперь
    общий парсер восстанавливает офсет (common/times.py).
    """
    now = datetime.now(UTC)
    _insert_points(station_fixture, [("temp", now - timedelta(minutes=5), 5.5)])
    base = f"/api/v1/telemetry/stations/{station_fixture['station']['id']}/series"
    headers = bearer(station_fixture["tokens"])
    offset_from = (now - timedelta(hours=1)).isoformat()  # ...+00:00
    offset_to = now.isoformat()

    # сырой '+' — httpx отправляет как есть, сервер получает пробел вместо '+'
    raw_plus = telemetry.get(f"{base}?t_from={offset_from}&t_to={offset_to}", headers=headers)
    assert raw_plus.status_code == 200, raw_plus.text

    # %2B — %-кодированный плюс
    encoded = telemetry.get(
        f"{base}?t_from={offset_from.replace('+', '%2B')}&t_to={offset_to.replace('+', '%2B')}",
        headers=headers,
    )
    assert encoded.status_code == 200

    # Z-форма (портал)
    z_form = telemetry.get(
        f"{base}?t_from={_iso(now - timedelta(hours=1))}&t_to={_iso(now)}",
        headers=headers,
    )
    assert z_form.status_code == 200

    for response in (raw_plus, encoded, z_form):
        temp = next(s for s in response.json()["series"] if s["code"] == "temp")
        assert [p["v"] for p in temp["points"]] == [5.5]


# ---------- Доменное ядро §8/§9 (ревизия 3, §22 п. 28) ----------

from urllib.parse import parse_qs, urlparse  # noqa: E402


def _invite_role(orgs: httpx.Client, org: dict, owner_tokens: dict, role: str) -> dict:
    """Приглашает аккаунт в организацию с ролью и возвращает его токены."""
    invite = orgs.post(
        "/api/v1/orgs/invites",
        json={"email": f"{role}-{uuid.uuid4().hex[:6]}@example.com", "role": role},
        headers=bearer(owner_tokens),
    )
    assert invite.status_code == 201, invite.text
    token = parse_qs(urlparse(invite.json()["url"]).query)["token"][0]
    own = register_org(orgs, org_name=f"Аккаунт {role}")
    own_tokens = login(orgs, own["email"], own["password"])
    accepted = orgs.post(
        "/api/v1/orgs/invites/accept", json={"token": token}, headers=bearer(own_tokens)
    )
    assert accepted.status_code == 200, accepted.text
    switched = orgs.post(
        f"/api/v1/auth/orgs/{org['org_id']}/switch", headers=bearer(own_tokens)
    )
    assert switched.status_code == 200, switched.text
    return switched.json() | {"refresh_token": own_tokens["refresh_token"]}


def _create_rule(telemetry: httpx.Client, tokens: dict, station_id: str, **overrides) -> dict:
    payload = {
        "param_code": "temp",
        "op": "lte",
        "value_high": 10.0,
        "duration_sec": 5,
        "hysteresis_pct": 5.0,
        "close_delay_sec": 5,
    }
    payload.update(overrides)
    response = telemetry.post(
        f"/api/v1/telemetry/stations/{station_id}/rules",
        json=payload,
        headers=bearer(tokens),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _events(telemetry: httpx.Client, tokens: dict, station_id: str, status: str = "all") -> list:
    return telemetry.get(
        f"/api/v1/telemetry/stations/{station_id}/events?status={status}",
        headers=bearer(tokens),
    ).json()


def test_23_normatives_catalog(station_fixture: dict, telemetry: httpx.Client) -> None:
    """§9: питьевой профиль — pH 6–9 и мутность ≤ 2,6 (СанПиН, нормативы),
    O₂ ≥ 6,0 и EC — экспертные с пометкой «не норматив»."""
    profiles = telemetry.get(
        "/api/v1/data/normatives", headers=bearer(station_fixture["tokens"])
    )
    assert profiles.status_code == 200
    drinking = next(p for p in profiles.json() if p["code"] == "drinking")
    values = {v["param_code"]: v for v in drinking["values"]}
    assert values["ph"]["op"] == "between"
    assert values["ph"]["value_low"] == 6.0 and values["ph"]["value_high"] == 9.0
    assert values["ph"]["status"] == "normative"
    assert "СанПиН" in values["ph"]["source"]
    assert values["turb"]["op"] == "lte" and values["turb"]["value_high"] == 2.6
    assert values["turb"]["status"] == "normative"
    assert values["do"]["op"] == "gte" and values["do"]["value_low"] == 6.0
    assert values["do"]["status"] == "expert"
    assert "не норматив" in values["do"]["note"]
    assert values["ec"]["status"] == "expert"


def test_24_rules_crud_and_rbac(
    station_fixture: dict, orgs: httpx.Client, telemetry: httpx.Client
) -> None:
    """CRUD правил: operator+; viewer — 403; чужая организация — 404;
    between без границ — 422; дубликат параметра — 409; удаление закрывает
    открытые события и сохраняет историю."""
    tokens = station_fixture["tokens"]
    station_id = station_fixture["station"]["id"]
    viewer = _invite_role(orgs, station_fixture["org"], tokens, "viewer")

    # viewer не создаёт и не удаляет правила
    denied = telemetry.post(
        f"/api/v1/telemetry/stations/{station_id}/rules",
        json={"param_code": "temp", "op": "lte", "value_high": 25.0},
        headers=bearer(viewer),
    )
    assert denied.status_code == 403

    rule = _create_rule(telemetry, tokens, station_id)
    assert rule["op"] == "lte" and rule["value_high"] == 10.0

    # between без value_low — 422
    bad = telemetry.post(
        f"/api/v1/telemetry/stations/{station_id}/rules",
        json={"param_code": "ph", "op": "between", "value_high": 9.0},
        headers=bearer(tokens),
    )
    assert bad.status_code == 422

    # дубликат правила на тот же параметр — 409
    duplicate = telemetry.post(
        f"/api/v1/telemetry/stations/{station_id}/rules",
        json={"param_code": "temp", "op": "lte", "value_high": 20.0},
        headers=bearer(tokens),
    )
    assert duplicate.status_code == 409

    # PATCH: правка порога и выключение
    patched = telemetry.patch(
        f"/api/v1/telemetry/stations/{station_id}/rules/{rule['id']}",
        json={"value_high": 12.0, "enabled": False},
        headers=bearer(tokens),
    )
    assert patched.status_code == 200
    assert patched.json()["value_high"] == 12.0 and patched.json()["enabled"] is False

    # чужая организация: правила чужой станции не видны (404 через equipment)
    other = register_org(orgs)
    other_tokens = login(orgs, other["email"], other["password"])
    foreign = telemetry.get(
        f"/api/v1/telemetry/stations/{station_id}/rules", headers=bearer(other_tokens)
    )
    assert foreign.status_code == 404

    # удаление правила с открытым событием: событие закрывается, история жива
    telemetry.patch(
        f"/api/v1/telemetry/stations/{station_id}/rules/{rule['id']}",
        json={"enabled": True},
        headers=bearer(tokens),
    )
    now = datetime.now(UTC)
    _intake(
        telemetry, station_fixture["station"]["device_key"],
        [{"ts": now.isoformat(), "values": {"temp": 12.5}},
         {"ts": (now + timedelta(seconds=5)).isoformat(), "values": {"temp": 12.5}}],
    )
    assert len(_events(telemetry, tokens, station_id, status="open")) == 1

    deleted = telemetry.delete(
        f"/api/v1/telemetry/stations/{station_id}/rules/{rule['id']}",
        headers=bearer(tokens),
    )
    assert deleted.status_code == 204
    closed = _events(telemetry, tokens, station_id, status="closed")
    assert len(closed) == 1
    assert closed[0]["close_reason"] == "правило удалено"
    assert closed[0]["param_code"] == "temp"  # снимок пережил удаление правила
    assert _events(telemetry, tokens, station_id, status="open") == []


def test_25_episode_open_close_and_backfill(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """§8: эпизод открывается при непрерывном превышении >= duration, закрывается
    возвратом в норму (гистерезис), удерживаемым close_delay; исторический
    пакет (is_backfill) события не открывает."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    station = create_station(equipment, tokens, expected_interval_s=5)
    _create_rule(telemetry, tokens, station["id"], duration_sec=5, close_delay_sec=5)
    device_key = station["device_key"]

    now = datetime.now(UTC)
    # Пачка 1: два превышения с шагом 5 с (poll=5, cutoff=10 с) -> открытие
    first = _intake(
        telemetry, device_key,
        [
            {"ts": (now - timedelta(seconds=5)).isoformat(), "values": {"temp": 12.0}},
            {"ts": now.isoformat(), "values": {"temp": 12.0}},
        ],
    )
    assert first.status_code == 200
    open_events = _events(telemetry, tokens, station["id"], status="open")
    assert len(open_events) == 1
    event = open_events[0]
    assert event["side"] == "above" and event["extremum_max"] == 12.0

    # Исторический пакет (год назад, далеко за cutoff 2x poll) — точки пишутся,
    # события не открываются и не влияют на открытый эпизод
    _intake(
        telemetry, device_key,
        [{"ts": (now - timedelta(days=365)).isoformat(), "values": {"temp": 40.0}}],
    )
    assert len(_events(telemetry, tokens, station["id"], status="open")) == 1
    assert len(_events(telemetry, tokens, station["id"])) == 1

    # Пачка 2: возврат в норму (8 <= 10 - 5%) -> close_delay 5 с удержания
    _intake(
        telemetry, device_key,
        [
            {"ts": (now + timedelta(seconds=5)).isoformat(), "values": {"temp": 8.0}},
            {"ts": (now + timedelta(seconds=10)).isoformat(), "values": {"temp": 8.0}},
        ],
    )
    events = _events(telemetry, tokens, station["id"])
    assert len(events) == 1
    assert events[0]["closed_at"] is not None
    assert events[0]["exceed_seconds"] >= 5


def test_26_episode_survives_batches_and_gap(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """§8/§16: непрерывность эпизода переживает границу пачки и «рестарт»
    (rule_state в БД); пропуск связи НЕ норма — разрыв времени не закрывает
    эпизод и не сбрасывает накопление (замена тестов воркера, §22 п. 29)."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    station = create_station(equipment, tokens, expected_interval_s=5)
    _create_rule(telemetry, tokens, station["id"], duration_sec=5, close_delay_sec=5)
    device_key = station["device_key"]

    now = datetime.now(UTC)
    _intake(
        telemetry, device_key,
        [
            {"ts": (now - timedelta(seconds=5)).isoformat(), "values": {"temp": 11.0}},
            {"ts": now.isoformat(), "values": {"temp": 11.0}},
        ],
    )
    opened = _events(telemetry, tokens, station["id"], status="open")
    assert len(opened) == 1

    # «Рестарт» = новый HTTP-вызов (процесс приёма не держит состояние в памяти);
    # пропуск 10 минут посреди превышения — эпизод продолжается, не закрывается
    _intake(
        telemetry, device_key,
        [{"ts": (now + timedelta(minutes=10)).isoformat(), "values": {"temp": 13.0}}],
    )
    still_open = _events(telemetry, tokens, station["id"], status="open")
    assert len(still_open) == 1
    assert still_open[0]["id"] == opened[0]["id"]  # тот же эпизод, не новый
    assert still_open[0]["extremum_max"] == 13.0  # экстремум обновился через пачку


def test_27_ack_and_close_rbac(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """§19.5: квитирование — operator+; повторное квитирование — 409;
    закрытие — с обязательной причиной, поля квитирования не затрагиваются."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    viewer = _invite_role(orgs, org, tokens, "viewer")
    station = create_station(equipment, tokens, expected_interval_s=5)
    _create_rule(telemetry, tokens, station["id"])
    now = datetime.now(UTC)
    _intake(
        telemetry, station["device_key"],
        [
            {"ts": (now - timedelta(seconds=5)).isoformat(), "values": {"temp": 12.0}},
            {"ts": now.isoformat(), "values": {"temp": 12.0}},
        ],
    )
    event = _events(telemetry, tokens, station["id"], status="open")[0]

    denied = telemetry.post(
        f"/api/v1/telemetry/events/{event['id']}/ack",
        json={"note": "вижу"},
        headers=bearer(viewer),
    )
    assert denied.status_code == 403

    acked = telemetry.post(
        f"/api/v1/telemetry/events/{event['id']}/ack",
        json={"note": "принято в работу"},
        headers=bearer(tokens),
    )
    assert acked.status_code == 200
    assert acked.json()["ack_at"] is not None

    again = telemetry.post(
        f"/api/v1/telemetry/events/{event['id']}/ack", json={}, headers=bearer(tokens)
    )
    assert again.status_code == 409

    without_reason = telemetry.post(
        f"/api/v1/telemetry/events/{event['id']}/close", json={}, headers=bearer(tokens)
    )
    assert without_reason.status_code == 422

    closed = telemetry.post(
        f"/api/v1/telemetry/events/{event['id']}/close",
        json={"reason": "ложное срабатывание: дрейф датчика"},
        headers=bearer(tokens),
    )
    assert closed.status_code == 200
    body = closed.json()
    assert body["closed_at"] is not None
    assert body["close_reason"] == "ложное срабатывание: дрейф датчика"
    assert body["ack_at"] is not None  # квитирование пережило закрытие

    reopen = telemetry.post(
        f"/api/v1/telemetry/events/{event['id']}/close",
        json={"reason": "ещё раз"},
        headers=bearer(tokens),
    )
    assert reopen.status_code == 409


def test_28_value_correction_semantics(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """§8/§19.10: коррекция по естественному ключу — operator+, причина
    обязательна, аудит в той же транзакции, series отражает при следующем
    чтении, события не создаются и не переоцениваются; ts/source неизменяемы."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    viewer = _invite_role(orgs, org, tokens, "viewer")
    station = create_station(equipment, tokens, expected_interval_s=5)
    _create_rule(telemetry, tokens, station["id"])
    now = datetime.now(UTC)
    # открытое событие, которое коррекция НЕ должна закрыть
    _intake(
        telemetry, station["device_key"],
        [
            {"ts": (now - timedelta(seconds=5)).isoformat(), "values": {"temp": 12.0}},
            {"ts": now.isoformat(), "values": {"temp": 12.0}},
            {"ts": (now + timedelta(seconds=5)).isoformat(), "values": {"temp": 8.0}},
            {"ts": (now + timedelta(seconds=10)).isoformat(), "values": {"temp": 8.0}},
        ],
    )
    events_before = _events(telemetry, tokens, station["id"])

    # viewer не корректирует
    denied = telemetry.post(
        "/api/v1/telemetry/points/correct",
        json={
            "station_id": station["id"], "ts": now.isoformat(),
            "param_code": "temp", "value": 9.0, "reason": "правка",
        },
        headers=bearer(viewer),
    )
    assert denied.status_code == 403

    # причина обязательна
    no_reason = telemetry.post(
        "/api/v1/telemetry/points/correct",
        json={
            "station_id": station["id"], "ts": now.isoformat(),
            "param_code": "temp", "value": 9.0,
        },
        headers=bearer(tokens),
    )
    assert no_reason.status_code == 422

    corrected = telemetry.post(
        "/api/v1/telemetry/points/correct",
        json={
            "station_id": station["id"], "ts": now.isoformat(),
            "param_code": "temp", "value": 7.5, "reason": "калибровка: показание завышено",
        },
        headers=bearer(tokens),
    )
    assert corrected.status_code == 200
    assert corrected.json()["value"] == 7.5

    # series видит новое значение при следующем чтении
    series = telemetry.get(
        f"/api/v1/telemetry/stations/{station['id']}/series"
        f"?t_from={_iso(now - timedelta(minutes=5))}&t_to={_iso(now + timedelta(minutes=5))}",
        headers=bearer(tokens),
    )
    temp = next(s for s in series.json()["series"] if s["code"] == "temp")
    assert 7.5 in [p["v"] for p in temp["points"]]

    # события не переоцениваются: состав не изменился
    assert _events(telemetry, tokens, station["id"]) == events_before

    # смена качества: значение уходит из агрегатов (§19.7)
    to_suspect = telemetry.post(
        "/api/v1/telemetry/points/correct",
        json={
            "station_id": station["id"], "ts": now.isoformat(),
            "param_code": "temp", "quality": "s", "reason": "датчик неисправен",
        },
        headers=bearer(tokens),
    )
    assert to_suspect.status_code == 200
    series = telemetry.get(
        f"/api/v1/telemetry/stations/{station['id']}/series"
        f"?t_from={_iso(now - timedelta(minutes=5))}&t_to={_iso(now + timedelta(minutes=5))}",
        headers=bearer(tokens),
    )
    temp = next(s for s in series.json()["series"] if s["code"] == "temp")
    assert 7.5 not in [p["v"] for p in temp["points"]]

    # чужая организация -> 404
    other = register_org(orgs)
    other_tokens = login(orgs, other["email"], other["password"])
    foreign = telemetry.post(
        "/api/v1/telemetry/points/correct",
        json={
            "station_id": station["id"], "ts": now.isoformat(),
            "param_code": "temp", "value": 1.0, "reason": "чужая правка",
        },
        headers=bearer(other_tokens),
    )
    assert foreign.status_code == 404

    # аудит в той же транзакции: старое/новое значение и причина
    with owner_psql() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT payload FROM telemetry.audit_log WHERE action = 'value.correct' "
            "AND org_id = %s ORDER BY created_at DESC LIMIT 1",
            (org["org_id"],),
        )
        payload = cur.fetchone()[0]
    assert payload["reason"] == "датчик неисправен"
    assert payload["old_value"] == 7.5 and payload["new_quality"] == "s"


def test_29_summary_open_events(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """§5: открытые события — компонент сводки и отдельный список."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    station = create_station(equipment, tokens, expected_interval_s=5)
    _create_rule(telemetry, tokens, station["id"])
    now = datetime.now(UTC)
    _intake(
        telemetry, station["device_key"],
        [
            {"ts": (now - timedelta(seconds=5)).isoformat(), "values": {"temp": 12.0}},
            {"ts": now.isoformat(), "values": {"temp": 12.0}},
        ],
    )
    summary = telemetry.get("/api/v1/telemetry/summary", headers=bearer(tokens)).json()
    assert summary["open_events"] == 1

    opened = telemetry.get(
        "/api/v1/telemetry/events/open", headers=bearer(tokens)
    ).json()
    assert len(opened) == 1
    assert opened[0]["param_code"] == "temp"

    # изоляция: чужая организация не видит событий
    other = register_org(orgs)
    other_tokens = login(orgs, other["email"], other["password"])
    other_summary = telemetry.get(
        "/api/v1/telemetry/summary", headers=bearer(other_tokens)
    ).json()
    assert other_summary["open_events"] == 0


def test_30_operator_stats_guarded_for_api_key(
    station_fixture: dict, orgs: httpx.Client, telemetry: httpx.Client
) -> None:
    """G (ревизия 3): SECURITY DEFINER telemetry.operator_stats вызывается
    только после зависимости require_operator: API-ключ (не оператор) —
    401, член организации — 403 (см. test_19), оператор платформы — 200."""
    created = orgs.post(
        "/api/v1/orgs/api-keys", json={"name": "Внешняя система"},
        headers=bearer(station_fixture["tokens"]),
    ).json()
    api_key = telemetry.get(
        "/api/v1/operator/stats", headers={"X-Api-Key": created["key"]}
    )
    assert api_key.status_code == 401  # панель требует Bearer-токен оператора

    member = telemetry.get(
        "/api/v1/operator/stats", headers=bearer(station_fixture["tokens"])
    )
    assert member.status_code == 403  # test_19: не-оператор -> 403


def test_31_out_of_range_excluded_from_aggregates_counted_in_qc(
    station_fixture: dict, telemetry: httpx.Client
) -> None:
    """§8/§19.7: вне физического диапазона — quality='s': исключено из
    агрегатов (series), учтено в QC-счётчиках, событий не даёт."""
    device_key = station_fixture["station"]["device_key"]
    station_id = station_fixture["station"]["id"]
    now = datetime.now(UTC)
    _create_rule(telemetry, station_fixture["tokens"], station_id, value_high=10.0)
    _intake(
        telemetry, device_key,
        [
            {"ts": now.isoformat(), "values": {"temp": 300.0}},  # вне 0..14? нет: temp -5..40
            {"ts": (now + timedelta(seconds=5)).isoformat(), "values": {"temp": 300.0}},
        ],
    )
    # temp вне физического диапазона -5..40: точки сохранены с quality='s'
    series = telemetry.get(
        f"/api/v1/telemetry/stations/{station_id}/series"
        f"?t_from={_iso(now - timedelta(minutes=1))}&t_to={_iso(now + timedelta(minutes=1))}",
        headers=bearer(station_fixture["tokens"]),
    )
    temp = next(s for s in series.json()["series"] if s["code"] == "temp")
    assert temp["points"] == []  # из агрегатов исключено

    qc = telemetry.get(
        "/internal/qc-counters",
        params={
            "station_id": station_id,
            "t_from": _iso(now - timedelta(minutes=1)),
            "t_to": _iso(now + timedelta(minutes=1)),
        },
        headers={
            "X-Internal-Token": "test-internal-token",
            "X-Org-Id": station_fixture["org"]["org_id"],
        },
    )
    assert qc.status_code == 200
    temp_qc = next(i for i in qc.json()["items"] if i["code"] == "temp")
    assert temp_qc["out_of_range"] == 2
    assert temp_qc["ok"] == 0

    # out_of_range не даёт событий (правило есть, значения невалидны)
    assert _events(telemetry, station_fixture["tokens"], station_id) == []


# ---------- Приём: матрица аутентификации X-Station-Token (§22 п. 30) ----------
# Сценарий compose-smoke читал несуществующее поле «station_token», терял
# ключ и отправлял пустой заголовок. Матрица фиксирует фактическое поведение
# приёма: дыры аутентификации нет — пустой/отсутствующий/неизвестный/
# отозванный/истёкший grace ключ → 401; grace-окно ротации → 200.


def test_32_intake_auth_matrix_empty_missing_foreign(
    telemetry: httpx.Client,
) -> None:
    """Отсутствующий и пустой X-Station-Token → 401 station_token_required
    (до резолва, services/telemetry/routers/internal.py); правдоподобный
    «чужой» ключ (той же формы, но неизвестный системе) → 401
    bad_station_token (test_2 покрывает мусорный литерал)."""
    point = {"ts": datetime.now(UTC).isoformat(), "values": {"temp": 1.0}}

    missing = telemetry.post("/internal/data", json={"points": [point]})
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "station_token_required"

    empty = telemetry.post(
        "/internal/data", json={"points": [point]}, headers={"X-Station-Token": ""}
    )
    assert empty.status_code == 401
    assert empty.json()["error"]["code"] == "station_token_required"

    # «чужой»: ключ правдоподобной формы (secrets), которого нет ни у одной
    # станции — резолв 404 -> 401 bad_station_token (не 500 и не 403).
    foreign = _intake(telemetry, secrets.token_urlsafe(32), [point])
    assert foreign.status_code == 401
    assert foreign.json()["error"]["code"] == "bad_station_token"


def test_33_intake_grace_window_accepted(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """Ротация (BASELINE §4): прежний ключ в grace-окне 72 ч продолжает
    приниматься, новый активный ключ работает сразу после ротации."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    created = create_station(equipment, tokens)
    station_id, old_key = created["id"], created["device_key"]

    rotated = equipment.post(
        f"/api/v1/stations/{station_id}/keys", headers=bearer(tokens)
    )
    assert rotated.status_code == 201, rotated.text
    new_key = rotated.json()["device_key"]

    point = {"ts": datetime.now(UTC).isoformat(), "values": {"temp": 12.5}}
    assert _intake(telemetry, old_key, [point]).status_code == 200  # grace
    assert _intake(telemetry, new_key, [point]).status_code == 200  # active


def test_34_intake_grace_expired_401(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """Истёкший grace-ключ: equipment отвечает 404 key_expired, приём —
    401 bad_station_token (не 403/500). Окно истекает ДО первого резолва
    этого ключа — резолв-кэш (15 с) не маскирует проверку."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    created = create_station(equipment, tokens)
    station_id, old_key = created["id"], created["device_key"]

    rotated = equipment.post(
        f"/api/v1/stations/{station_id}/keys", headers=bearer(tokens)
    )
    assert rotated.status_code == 201, rotated.text

    with owner_psql() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE equipment.device_keys SET grace_until = now() - interval '1 hour' "
            "WHERE station_id = %s AND status = 'grace'",
            (station_id,),
        )
        conn.commit()

    point = {"ts": datetime.now(UTC).isoformat(), "values": {"temp": 12.5}}
    response = _intake(telemetry, old_key, [point])
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "bad_station_token"


def test_35_intake_revoked_key_401(
    orgs: httpx.Client, equipment: httpx.Client, telemetry: httpx.Client
) -> None:
    """Отозванный ключ: equipment.find_device_by_key матчит только
    active/grace — revoked не резолвится, приём даёт 401."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    created = create_station(equipment, tokens)
    station_id, key = created["id"], created["device_key"]

    keys = equipment.get(f"/api/v1/stations/{station_id}/keys", headers=bearer(tokens))
    assert keys.status_code == 200, keys.text
    key_id = next(k["id"] for k in keys.json() if k["status"] == "active")

    revoked = equipment.delete(
        f"/api/v1/stations/{station_id}/keys/{key_id}", headers=bearer(tokens)
    )
    assert revoked.status_code == 204, revoked.text

    point = {"ts": datetime.now(UTC).isoformat(), "values": {"temp": 12.5}}
    response = _intake(telemetry, key, [point])
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "bad_station_token"


# ---------- Песочница (B2, §6/§12/§19.7 — ревизия 5) ----------


def _public_ingest(
    telemetry: httpx.Client, device_key: str, points: list[dict], bearer_token: str | None = None
) -> httpx.Response:
    """POST /api/v1/ingest — публичный приём; канал задаётся наличием Bearer."""
    headers = {"X-Station-Token": device_key}
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"
    return telemetry.post("/api/v1/ingest", json={"points": points}, headers=headers)


def _point_sources(station: dict) -> dict[str, int]:
    """Распределение точек станции по источникам (device/sandbox)."""
    with owner_psql() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT p.source, count(*) FROM telemetry.points p
            JOIN equipment.parameters pr ON pr.id = p.parameter_id
            WHERE pr.station_id = %s GROUP BY p.source
            """,
            (station["id"],),
        )
        return {source: int(n) for source, n in cur.fetchall()}


def test_36_sandbox_channel_marks_source_and_excluded_from_aggregates(
    station_fixture: dict, orgs: httpx.Client, telemetry: httpx.Client
) -> None:
    """Песочница (§6/§12): Bearer владельца + ключ станции -> source='sandbox';
    точки исключены из агрегатов и порогов (инвариант §19.7), не перезаписывают
    данные устройства; канал без Bearer остаётся device."""
    tokens = station_fixture["tokens"]
    station = station_fixture["station"]
    key = station["device_key"]
    now = datetime.now(UTC)

    # 1) канал устройства: 201, source='device'
    device = _public_ingest(
        telemetry, key, [{"ts": _iso(now), "values": {"temp": 20.0, "ph": 7.2}}]
    )
    assert device.status_code == 201, device.text
    # повтор тем же составом — идемпотентный дубликат: 200 (§6)
    duplicate = _public_ingest(
        telemetry, key, [{"ts": _iso(now), "values": {"temp": 20.0, "ph": 7.2}}]
    )
    assert duplicate.status_code == 200

    # 2) канал песочницы: 201, source='sandbox'
    sandbox = _public_ingest(
        telemetry,
        key,
        [{"ts": _iso(now + timedelta(seconds=30)), "values": {"temp": 25.0, "ph": 7.1}}],
        bearer_token=tokens["access_token"],
    )
    assert sandbox.status_code == 201, sandbox.text
    sources = _point_sources(station)
    assert sources.get("device") == 2 and sources.get("sandbox") == 2

    # 3) агрегаты по умолчанию — только устройство: среднее temp в окне
    # считается по device-точкам, песочница (25.0) не влияет
    series = telemetry.get(
        f"/api/v1/telemetry/stations/{station['id']}/series"
        f"?t_from={_iso(now - timedelta(minutes=5))}&t_to={_iso(now + timedelta(minutes=5))}",
        headers=bearer(tokens),
    ).json()["series"]
    temp = next(s for s in series if s["code"] == "temp")
    assert temp["raw_points"] == 1  # только device-точка
    values = [p["v"] for p in temp["points"]]
    assert values == [20.0]

    # 4) полнота и QC: песочница не считается полученной и не выглядит выбросом
    completeness = telemetry.get(
        f"/api/v1/telemetry/stations/{station['id']}/completeness"
        f"?t_from={_iso(now - timedelta(minutes=5))}&t_to={_iso(now + timedelta(minutes=5))}",
        headers=bearer(tokens),
    ).json()["items"]
    temp_comp = next(i for i in completeness if i["code"] == "temp")
    assert temp_comp["received"] == 1

    # 5) пороги: правило ph lte 9; песочница с ph=12 события НЕ открывает,
    #    тот же состав от устройства — открывает (§19.7)
    _create_rule(
        telemetry, tokens, station["id"],
        param_code="ph", op="lte", value_high=9.0, duration_sec=0,
        hysteresis_pct=5.0, close_delay_sec=0,
    )
    sandbox_breach = _public_ingest(
        telemetry,
        key,
        [{"ts": _iso(now + timedelta(minutes=1)), "values": {"ph": 12.0}}],
        bearer_token=tokens["access_token"],
    )
    assert sandbox_breach.status_code == 201, sandbox_breach.text
    assert _events(telemetry, tokens, station["id"], status="open") == []

    device_breach = _public_ingest(
        telemetry, key, [{"ts": _iso(now + timedelta(minutes=2)), "values": {"ph": 12.0}}]
    )
    assert device_breach.status_code == 201
    open_events = _events(telemetry, tokens, station["id"], status="open")
    assert len(open_events) == 1
    assert open_events[0]["param_code"] == "ph"


def test_37_sandbox_never_overwrites_device(
    station_fixture: dict, telemetry: httpx.Client
) -> None:
    """Тестовые данные песочницы не перезаписывают устройство (§19.7):
    песочный пакет на существующий ts — 200 без изменений, точка остаётся
    source='device' со значением устройства."""
    tokens = station_fixture["tokens"]
    station = station_fixture["station"]
    key = station["device_key"]
    ts = datetime.now(UTC)

    first = _public_ingest(telemetry, key, [{"ts": _iso(ts), "values": {"temp": 20.0}}])
    assert first.status_code == 201

    # песочница бьёт в тот же ts значением 99 — устройство не тронуто
    attempt = _public_ingest(
        telemetry, key, [{"ts": _iso(ts), "values": {"temp": 99.0}}],
        bearer_token=tokens["access_token"],
    )
    assert attempt.status_code == 200  # дубль, новых точек нет (§6)
    sources = _point_sources(station)
    assert sources.get("device") == 1 and "sandbox" not in sources

    series = telemetry.get(
        f"/api/v1/telemetry/stations/{station['id']}/series"
        f"?t_from={_iso(ts - timedelta(minutes=5))}&t_to={_iso(ts + timedelta(minutes=5))}",
        headers=bearer(tokens),
    ).json()["series"]
    temp = next(s for s in series if s["code"] == "temp")
    assert [p["v"] for p in temp["points"]] == [20.0]


def test_38_ingest_channel_auth_matrix(
    station_fixture: dict, orgs: httpx.Client, telemetry: httpx.Client
) -> None:
    """Матрица каналов /api/v1/ingest (§6): без Bearer — device; битый Bearer —
    401; Bearer чужой организации — 403; viewer — 403; пустой ключ — 401."""
    tokens = station_fixture["tokens"]
    org = station_fixture["org"]
    station = station_fixture["station"]
    key = station["device_key"]
    now = datetime.now(UTC)
    point = [{"ts": _iso(now + timedelta(seconds=i)), "values": {"temp": 21.0}} for i in range(4)]

    # без Bearer — канал устройства: 201, source='device'
    plain = _public_ingest(telemetry, key, [point[0]])
    assert plain.status_code == 201
    assert _point_sources(station).get("device") == 1

    # битый Bearer — 401 до резолва и записи (откат в device был бы дырой)
    broken = _public_ingest(telemetry, key, [point[1]], bearer_token="garbage-token")
    assert broken.status_code == 401
    assert broken.json()["error"]["code"] == "invalid_token"

    # Bearer валиден, но организация чужая — 403 (org от станции, не от JWT)
    other = register_org(orgs)
    other_tokens = login(orgs, other["email"], other["password"])
    foreign = _public_ingest(telemetry, key, [point[1]], bearer_token=other_tokens["access_token"])
    assert foreign.status_code == 403
    assert foreign.json()["error"]["code"] == "sandbox_foreign_org"

    # viewer своей организации — 403 (нужен operator/owner, §6/§12)
    viewer = _invite_role(orgs, org, tokens, "viewer")
    denied = _public_ingest(telemetry, key, [point[2]], bearer_token=viewer["access_token"])
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "sandbox_role_required"

    # пустой/отсутствующий ключ — 401 station_token_required (до резолва)
    missing = telemetry.post("/api/v1/ingest", json={"points": point[3:]})
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "station_token_required"
    empty = _public_ingest(telemetry, "", [point[3]])
    assert empty.status_code == 401
    assert empty.json()["error"]["code"] == "station_token_required"

    # неудачные попытки ничего не записали
    assert _point_sources(station) == {"device": 1}


def test_39_retention_batched_delete_by_plan_horizon(
    orgs: httpx.Client, equipment: httpx.Client
) -> None:
    """Ретенция (B5/§6/§14): пакетный DELETE по горизонту плана каждой
    организации не падает; Free 30 суток чистит точки старше 30 дней,
    Pro 90 — старше 90; свежие точки не затрагиваются."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from services.telemetry.retention import retention_step
    from tests.conftest import ORGS_BASE, TELEMETRY_URL

    free_org = register_org(orgs, tariff="free")
    pro_org = register_org(orgs, tariff="pro")
    free_tokens = login(orgs, free_org["email"], free_org["password"])
    pro_tokens = login(orgs, pro_org["email"], pro_org["password"])
    free_station = create_station(equipment, free_tokens)
    pro_station = create_station(equipment, pro_tokens)

    now = datetime.now(UTC)
    # Free: точка 40 суток (за горизонтом 30) и 10 суток (в горизонте)
    # Pro: точка 40 суток (в горизонте 90 — остаётся) и 100 суток (за горизонтом)
    _insert_points(
        {"org": free_org, "station": free_station},
        [
            ("temp", now - timedelta(days=40, minutes=-1), 11.0),
            ("temp", now - timedelta(days=10), 12.0),
        ],
    )
    _insert_points(
        {"org": pro_org, "station": pro_station},
        [
            ("temp", now - timedelta(days=40, minutes=-1), 21.0),
            ("temp", now - timedelta(days=100, minutes=-1), 22.0),
        ],
    )

    engine = create_engine(TELEMETRY_URL)
    factory = sessionmaker(bind=engine)
    try:
        deleted = retention_step(factory, ORGS_BASE, "test-internal-token")
    finally:
        engine.dispose()
    # удалены как минимум наши две строки (40 сут Free за горизонтом 30 и
    # 100 сут Pro за горизонтом 90); в полном прогоне retention заодно чистит
    # исторические точки других тестов (45 сут у test_13, 365 сут у test_26) —
    # точное число зависит от порядка, поэтому нижняя граница.
    assert deleted >= 2, deleted

    def remaining(station: dict) -> list[float]:
        with owner_psql() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.value FROM telemetry.points p
                JOIN equipment.parameters pr ON pr.id = p.parameter_id
                WHERE pr.station_id = %s ORDER BY p.ts
                """,
                (station["id"],),
            )
            return [float(v) for v, in cur.fetchall()]

    # Free: осталась только точка 10 суток (12.0); 40-суточная удалена
    assert remaining(free_station) == [12.0]
    # Pro: осталась точка 40 суток (21.0); 100-суточная удалена
    assert remaining(pro_station) == [21.0]
