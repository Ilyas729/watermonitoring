"""Сквозная матрица ролей через HTTP (B7): viewer / operator / owner / platform_admin.

Проверяется фактический ответ бэкенда для каждой роли на ключевых
эндпоинтах всех четырёх сервисов; скрытие элементов в портале — по этим же
правилам.
"""
from __future__ import annotations

import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from tests.conftest import bearer, create_station, login, owner_psql, register_org

pytestmark = pytest.mark.orgs

PARAMS = [
    {"code": "temp", "unit": "°C", "min_value": -5.0, "max_value": 40.0},
]


def _invite_into(
    orgs: httpx.Client, org: dict, owner_tokens: dict, email: str, password: str, role: str
) -> dict:
    """Регистрирует пользователя и приглашает его в указанную организацию."""
    invite = orgs.post(
        "/api/v1/orgs/invites",
        json={"email": email, "role": role},
        headers=bearer(owner_tokens),
    )
    assert invite.status_code == 201, invite.text
    token = parse_qs(urlparse(invite.json()["url"]).query)["token"][0]
    # Пользователь принимает приглашение своим аккаунтом (регистрация + логин).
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
    return switched.json() | {"refresh_token": own_tokens["refresh_token"],
                              "user_id": own["user_id"]}


@pytest.fixture(scope="module")
def matrix_world(orgs, equipment) -> dict:
    """Одна организация с owner + operator + viewer и одной станцией."""
    org = register_org(orgs, tariff="pro")  # 20 станций — без упора в квоту free
    owner = login(orgs, org["email"], org["password"])
    station = create_station(equipment, owner)

    operator = _invite_into(
        orgs, org, owner, f"op-{uuid.uuid4().hex[:6]}@example.com", "Passw0rd123", "operator"
    )
    viewer = _invite_into(
        orgs, org, owner, f"vw-{uuid.uuid4().hex[:6]}@example.com", "Passw0rd123", "viewer"
    )
    return {
        "org": org,
        "owner": owner,
        "operator": operator,
        "viewer": viewer,
        "viewer_user_id": viewer["user_id"],
        "station": station,
    }


def _operator_user(orgs: httpx.Client) -> dict:
    from services.orgs.security import hash_password

    email = f"platform-op-{uuid.uuid4().hex[:6]}@example.com"
    with owner_psql() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO orgs.users (email, password_hash, name, is_operator, email_verified_at) "
            "VALUES (%s, %s, %s, true, now())",
            (email, hash_password("Oper1234"), "Платформенный оператор"),
        )
        conn.commit()
    return login(orgs, email, "Oper1234")


MATRIX_CASES = [
    # (название, сервис, метод+путь, роли -> ожидаемый статус)
    ("список станций", "equipment", "GET /api/v1/stations", {"owner": 200, "operator": 200, "viewer": 200}),
    ("создание станции", "equipment", "POST /api/v1/stations", {"owner": 201, "operator": 201, "viewer": 403}),
    ("ключи станции", "equipment", "GET /api/v1/stations/{sid}/keys", {"owner": 200, "operator": 200, "viewer": 403}),
    ("ротация ключа", "equipment", "POST /api/v1/stations/{sid}/keys", {"owner": 201, "operator": 201, "viewer": 403}),
    ("ряд станции", "telemetry", "GET /api/v1/telemetry/summary", {"owner": 200, "operator": 200, "viewer": 200}),
    ("создание отчёта", "reports", "POST /api/v1/reports", {"owner": 202, "operator": 202, "viewer": 403}),
    ("список отчётов", "reports", "GET /api/v1/reports", {"owner": 200, "operator": 200, "viewer": 200}),
    ("журнал аудита", "orgs", "GET /api/v1/orgs/audit", {"owner": 200, "operator": 200, "viewer": 403}),
    ("экспорт аудита", "orgs", "GET /api/v1/orgs/audit/export", {"owner": 200, "operator": 200, "viewer": 403}),
    ("план и потребление", "orgs", "GET /api/v1/orgs/usage", {"owner": 200, "operator": 200, "viewer": 200}),
    ("API-ключи: список", "orgs", "GET /api/v1/orgs/api-keys", {"owner": 200, "operator": 200, "viewer": 403}),
    ("API-ключи: создание", "orgs", "POST /api/v1/orgs/api-keys", {"owner": 201, "operator": 201, "viewer": 403}),
    ("переименование орг.", "orgs", "PATCH /api/v1/orgs", {"owner": 200, "operator": 200, "viewer": 403}),
    ("смена плана", "orgs", "POST /api/v1/orgs/plan", {"owner": 200, "operator": 403, "viewer": 403}),
    ("состав: список", "orgs", "GET /api/v1/orgs/members", {"owner": 200, "operator": 200, "viewer": 200}),
    ("смена роли участника", "orgs", "PATCH /api/v1/orgs/members/{uid}",
     {"owner": 200, "operator": 403, "viewer": 403}),
]


@pytest.mark.parametrize(
    "name,service,call,expected",
    MATRIX_CASES,
    ids=[case[0] for case in MATRIX_CASES],
)
def test_role_matrix(
    matrix_world: dict,
    orgs: httpx.Client,
    equipment: httpx.Client,
    telemetry: httpx.Client,
    reports: httpx.Client,
    name: str,
    service: str,
    call: str,
    expected: dict,
) -> None:
    clients = {
        "orgs": orgs,
        "equipment": equipment,
        "telemetry": telemetry,
        "reports": reports,
    }
    method, path = call.split(" ", 1)
    path = path.replace("{sid}", matrix_world["station"]["id"])
    path = path.replace("{uid}", matrix_world["viewer_user_id"])

    def station_body() -> dict:
        return {"code": f"m-{uuid.uuid4().hex[:6]}", "name": "Матрица", "params": PARAMS}

    bodies = {
        "POST /api/v1/stations": None,  # уникальный код генерируется на каждый вызов
        "POST /api/v1/stations/{sid}/keys": None,
        "POST /api/v1/reports": {
            "kind": "pdf_station_daily",
            "params": {"station_id": matrix_world["station"]["id"], "date": "2026-12-18"},
        },
        "POST /api/v1/orgs/api-keys": {"name": "Ключ матрицы"},
        "PATCH /api/v1/orgs": {"name": "Переименованная матрица"},
        "POST /api/v1/orgs/plan": {"plan": "free"},
        "PATCH /api/v1/orgs/members/{uid}": {"role": "viewer"},
    }
    body = bodies.get(call)

    for role, status in expected.items():
        if call == "POST /api/v1/stations":
            body = station_body()  # уникальный код для каждой роли
        tokens = matrix_world[role]
        response = clients[service].request(
            method, path, json=body, headers=bearer(tokens)
        )
        assert response.status_code == status, (
            f"{name} [{role}]: {method} {path} -> {response.status_code} "
            f"{response.text[:120]}, ожидалось {status}"
        )


def test_platform_admin_sees_only_operator_panel(
    matrix_world: dict, orgs: httpx.Client, telemetry: httpx.Client
) -> None:
    """Платформенный оператор: панель доступна, орг-эндпоинты — 403 без контекста."""
    operator = _operator_user(orgs)
    stats = telemetry.get("/api/v1/operator/stats", headers=bearer(operator))
    assert stats.status_code == 200

    # Без организации access-токен не привязан к контексту — 403.
    usage = orgs.get("/api/v1/orgs/usage", headers=bearer(operator))
    assert usage.status_code == 403
    stations = telemetry.get("/api/v1/telemetry/summary", headers=bearer(operator))
    assert stations.status_code == 403


def test_viewer_token_cannot_create_report_even_with_replay(
    matrix_world: dict, reports: httpx.Client
) -> None:
    """Повтор с тем же токеном (после попытки refresh) всё равно 403."""
    viewer = matrix_world["viewer"]
    for _ in range(2):
        response = reports.post(
            "/api/v1/reports",
            json={"kind": "pdf_org_summary",
                  "params": {"t_from": "2026-12-01T00:00:00+00:00",
                             "t_to": "2026-12-18T00:00:00+00:00"}},
            headers=bearer(viewer),
        )
        assert response.status_code == 403
