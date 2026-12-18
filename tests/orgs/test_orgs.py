"""Тесты сервиса orgs: регистрация, изоляция RLS, роли, приглашения, API-ключи, аудит."""
from __future__ import annotations

import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from tests.conftest import bearer, login, owner_psql, register_org

pytestmark = pytest.mark.orgs


def _make_user_in_org(orgs: httpx.Client, role: str = "viewer") -> dict:
    """Второй пользователь: отдельная регистрация + приглашение в первую организацию."""
    org = register_org(orgs)
    owner = login(orgs, org["email"], org["password"])
    second = register_org(orgs, org_name=f"Вторая {uuid.uuid4().hex[:6]}")
    second_tokens = login(orgs, second["email"], second["password"])
    invite = orgs.post(
        "/api/v1/orgs/invites",
        json={"email": second["email"], "role": role},
        headers=bearer(owner),
    )
    assert invite.status_code == 201, invite.text
    token = parse_qs(urlparse(invite.json()["url"]).query)["token"][0]
    accepted = orgs.post(
        "/api/v1/orgs/invites/accept",
        json={"token": token},
        headers=bearer(second_tokens),
    )
    assert accepted.status_code == 200, accepted.text
    # переключаемся в контекст первой организации
    switched = orgs.post(f"/api/v1/auth/orgs/{org['org_id']}/switch", headers=bearer(second_tokens))
    assert switched.status_code == 200, switched.text
    return {
        "org": org,
        "owner": owner,
        "second_user_id": second["user_id"],
        "second_email": second["email"],
        "second_password": second["password"],
        "second_tokens": switched.json() | {"refresh_token": second_tokens["refresh_token"]},
    }


# ---------- 1-3: регистрация ----------


def test_1_register_creates_org_owner_membership(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    response = orgs.get("/api/v1/orgs", headers=bearer(tokens))
    assert response.status_code == 200
    body = response.json()
    assert str(body["id"]) == org["org_id"]

    me = orgs.get("/api/v1/users/me", headers=bearer(tokens)).json()
    assert me["email"] == org["email"]
    assert me["memberships"][0]["role"] == "owner"


def test_2_register_duplicate_email_409(orgs: httpx.Client) -> None:
    first = register_org(orgs)
    response = orgs.post(
        "/api/v1/orgs/register",
        json={
            "org_name": "Другая организация",
            "email": first["email"],
            "password": "Passw0rd123",
            "user_name": "Повтор",
        },
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_taken"


def test_3_register_weak_password_422(orgs: httpx.Client) -> None:
    response = orgs.post(
        "/api/v1/orgs/register",
        json={
            "org_name": "Слабый пароль",
            "email": f"weak-{uuid.uuid4().hex[:8]}@example.com",
            "password": "short",
            "user_name": "Тест",
        },
    )
    assert response.status_code == 422


# ---------- 4-6: доступ и изоляция RLS ----------


def test_4_get_org_unauthorized_401(orgs: httpx.Client) -> None:
    assert orgs.get("/api/v1/orgs").status_code == 401


def test_5_get_org_shows_own_org(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    body = orgs.get("/api/v1/orgs", headers=bearer(tokens)).json()
    assert body["tariff"] in {"free", "pro"}
    assert body["name"].startswith("Тестовая")


def test_6_rls_cross_org_invisible(orgs: httpx.Client) -> None:
    org_a = register_org(orgs)
    tokens_a = login(orgs, org_a["email"], org_a["password"])
    org_b = register_org(orgs)
    tokens_b = login(orgs, org_b["email"], org_b["password"])

    members_b = orgs.get("/api/v1/orgs/members", headers=bearer(tokens_b)).json()
    emails_b = {m["email"] for m in members_b}
    assert org_a["email"] not in emails_b  # A невидим внутри B

    audit_a = orgs.get("/api/v1/orgs/audit", headers=bearer(tokens_a)).json()
    assert all(item["entity"] != "invite" or False for item in audit_a["items"])


def test_7_update_org_by_owner_200(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    response = orgs.patch(
        "/api/v1/orgs", json={"name": "Новое название"}, headers=bearer(tokens)
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Новое название"


def test_8_update_org_by_viewer_403(orgs: httpx.Client) -> None:
    fixture = _make_user_in_org(orgs, role="viewer")
    response = orgs.patch(
        "/api/v1/orgs", json={"name": "Взлом"}, headers=bearer(fixture["second_tokens"])
    )
    assert response.status_code == 403


# ---------- 9-11: приглашения ----------


def test_9_invite_created_and_url_returned(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    invite = orgs.post(
        "/api/v1/orgs/invites",
        json={"email": f"invitee-{uuid.uuid4().hex[:6]}@example.com", "role": "viewer"},
        headers=bearer(tokens),
    )
    assert invite.status_code == 201
    body = invite.json()
    assert "token=" in body["url"]
    assert body["role"] == "viewer"
    listed = orgs.get("/api/v1/orgs/invites", headers=bearer(tokens)).json()
    assert any(i["id"] == body["id"] for i in listed)


def test_10_invite_accept_adds_membership_with_role(orgs: httpx.Client) -> None:
    fixture = _make_user_in_org(orgs, role="viewer")
    members = orgs.get("/api/v1/orgs/members", headers=bearer(fixture["owner"])).json()
    target = next(m for m in members if m["email"] == fixture["second_email"])
    assert target["role"] == "viewer"


def test_11_invite_expired_rejected(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    invite = orgs.post(
        "/api/v1/orgs/invites",
        json={"email": f"late-{uuid.uuid4().hex[:6]}@example.com", "role": "viewer"},
        headers=bearer(tokens),
    ).json()
    token = parse_qs(urlparse(invite["url"]).query)["token"][0]

    import hashlib

    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with owner_psql() as conn, conn.cursor() as cur:
        cur.execute("SELECT set_config('app.org_id', %s, false)", (org["org_id"],))
        cur.execute(
            "UPDATE orgs.invites SET expires_at = now() - interval '1 hour' WHERE token_hash = %s",
            (token_hash,),
        )
        conn.commit()

    other = register_org(orgs)
    other_tokens = login(orgs, other["email"], other["password"])
    response = orgs.post(
        "/api/v1/orgs/invites/accept", json={"token": token}, headers=bearer(other_tokens)
    )
    assert response.status_code == 410
    assert response.json()["error"]["code"] == "invite_expired"


# ---------- 12-13: роли и состав ----------


def test_12_role_change_by_owner(orgs: httpx.Client) -> None:
    fixture = _make_user_in_org(orgs, role="viewer")
    response = orgs.patch(
        f"/api/v1/orgs/members/{fixture['second_user_id']}",
        json={"role": "operator"},
        headers=bearer(fixture["owner"]),
    )
    assert response.status_code == 200
    assert response.json()["role"] == "operator"


def test_13_cannot_remove_last_owner_409(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    me = orgs.get("/api/v1/users/me", headers=bearer(tokens)).json()
    response = orgs.delete(f"/api/v1/orgs/members/{me['id']}", headers=bearer(tokens))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "last_owner"


# ---------- 14-15: API-ключи ----------


def test_14_api_key_secret_shown_once_list_masked(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    created = orgs.post(
        "/api/v1/orgs/api-keys", json={"name": "Интеграция"}, headers=bearer(tokens)
    ).json()
    assert created["key"].startswith("gm_")

    listed = orgs.get("/api/v1/orgs/api-keys", headers=bearer(tokens)).json()
    assert len(listed) == 1
    assert listed[0]["key_prefix"] == created["key"][:10]
    assert "key" not in listed[0]
    assert listed[0]["name"] == "Интеграция"


def test_15_api_key_revoked_rejected(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    created = orgs.post(
        "/api/v1/orgs/api-keys", json={"name": "Внешняя система"}, headers=bearer(tokens)
    ).json()
    revoked = orgs.delete(f"/api/v1/orgs/api-keys/{created['id']}", headers=bearer(tokens))
    assert revoked.status_code == 204

    import hashlib

    key_hash = hashlib.sha256(created["key"].encode()).hexdigest()
    with owner_psql() as conn, conn.cursor() as cur:
        cur.execute("SELECT orgs.api_key_org(%s)", (key_hash,))
        assert cur.fetchone()[0] is None  # отозванный ключ не даёт контекст


# ---------- 16-17: аудит и RLS на уровне SQL ----------


def test_16_audit_log_records_invite(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    orgs.post(
        "/api/v1/orgs/invites",
        json={"email": f"audit-{uuid.uuid4().hex[:6]}@example.com", "role": "viewer"},
        headers=bearer(tokens),
    )
    audit = orgs.get("/api/v1/orgs/audit", headers=bearer(tokens)).json()["items"]
    assert any(item["action"] == "invite.create" for item in audit)


def test_17_rls_raw_sql_without_context_empty(orgs: httpx.Client) -> None:
    """Прямой SQL от роли orgs_app без set_config не видит ни одной строки."""
    import psycopg

    register_org(orgs)  # гарантируем наличие данных
    from tests.conftest import ORG_URL

    with psycopg.connect(ORG_URL.replace("postgresql+psycopg://", "postgresql://")) as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM orgs.memberships")
        memberships = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM orgs.organizations")
        organizations = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM orgs.api_keys")
        keys = cur.fetchone()[0]
    assert (memberships, organizations, keys) == (0, 0, 0)
