"""Тесты идентичности (контекст auth в сервисе orgs — A1): логин, ротация
refresh с отзывом семейства, JWKS, мультиорг, почтовые токены, аудит входа (B2)."""
from __future__ import annotations

import base64
import json
import re
import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest

from common.settings import BASE_DIR
from tests.conftest import bearer, login, owner_psql, register_org

pytestmark = pytest.mark.orgs


def _jwt_header(token: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(token.split(".")[0] + "=="))


def _extract_token_from_outbox(recipient: str) -> str:
    """Транспорт dir: письмо лежит файлом .eml в var/outbox (BASELINE §15)."""
    import email as email_lib

    outbox = BASE_DIR / "var" / "outbox"
    files = sorted(outbox.glob("*.eml"), key=lambda p: p.stat().st_mtime, reverse=True)
    pattern = re.compile(r"token=([A-Za-z0-9_\-]+)")
    for path in files[:30]:
        message = email_lib.message_from_bytes(
            path.read_bytes(), policy=email_lib.policy.default
        )
        if recipient.lower() not in (message.get("To") or "").lower():
            continue
        body = message.get_body(preferencelist=("plain",))
        text = body.get_content() if body else path.read_text(encoding="utf-8", errors="ignore")
        match = pattern.search(text)
        if match:
            return match.group(1)
    raise AssertionError(f"Письмо для {recipient} не найдено в {outbox}")


def test_1_login_returns_tokens_and_org(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    body = login(orgs, org["email"], org["password"])
    assert body["access_token"].count(".") == 2
    assert len(body["refresh_token"]) > 30
    assert body["org"]["org_id"] == org["org_id"]
    assert body["memberships"][0]["role"] == "owner"
    assert body["org"]["tariff"] == "free"


def test_2_login_wrong_password_401(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    response = orgs.post(
        "/api/v1/auth/login", json={"email": org["email"], "password": "WrongPass1"}
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


def test_3_access_token_rs256_kid_matches_jwks(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    body = login(orgs, org["email"], org["password"])
    header = _jwt_header(body["access_token"])
    assert header["alg"] == "RS256"

    jwks = orgs.get("/api/v1/auth/jwks").json()
    kids = {key["kid"] for key in jwks["keys"]}
    assert header["kid"] in kids
    key = next(k for k in jwks["keys"] if k["kid"] == header["kid"])
    assert key["kty"] == "RSA" and key["use"] == "sig"

    claims = jwt.decode(
        body["access_token"],
        key=jwt.PyJWK.from_dict(key).key,
        algorithms=["RS256"],
        issuer="gidromonitor/auth",
    )
    assert claims["sub"] == org["user_id"]
    assert claims["org"] == org["org_id"]
    assert claims["typ"] == "access"


def test_4_refresh_rotates_and_revokes_old(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    first = login(orgs, org["email"], org["password"])
    second = orgs.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert second.status_code == 200
    new_tokens = second.json()

    # Цепочка ротации продолжает работать, пока никто не переигрывает старый токен.
    third = orgs.post("/api/v1/auth/refresh", json={"refresh_token": new_tokens["refresh_token"]})
    assert third.status_code == 200

    # Повторное использование отозванного токена отклоняется (и гасит семейство,
    # детально — test_5).
    replay = orgs.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert replay.status_code == 401  # старый refresh отозван ротацией


def test_5_refresh_reuse_revokes_whole_family(orgs: httpx.Client) -> None:
    """Повторное использование отозванного refresh гасит всё семейство (BASELINE §7)."""
    org = register_org(orgs)
    first = login(orgs, org["email"], org["password"])
    second = orgs.post(
        "/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]}
    ).json()
    third = orgs.post(
        "/api/v1/auth/refresh", json={"refresh_token": second["refresh_token"]}
    ).json()

    # Повторное использование ПЕРВОГО токена: семья отзывается целиком.
    replay = orgs.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert replay.status_code == 401

    # Валидный третий токен той же семьи тоже отозван.
    after_replay = orgs.post(
        "/api/v1/auth/refresh", json={"refresh_token": third["refresh_token"]}
    )
    assert after_replay.status_code == 401


def test_6_logout_revokes_refresh(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    response = orgs.post(
        "/api/v1/auth/logout",
        json={"refresh_token": tokens["refresh_token"]},
        headers=bearer(tokens),
    )
    assert response.status_code == 204
    replay = orgs.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert replay.status_code == 401


def test_7_multiorg_list_and_switch(orgs: httpx.Client) -> None:
    first = register_org(orgs)
    first_tokens = login(orgs, first["email"], first["password"])

    second = register_org(orgs, org_name="Вторая организация")
    second_tokens = login(orgs, second["email"], second["password"])

    invite = orgs.post(
        "/api/v1/orgs/invites",
        json={"email": second["email"], "role": "viewer"},
        headers=bearer(first_tokens),
    ).json()
    token = parse_qs(urlparse(invite["url"]).query)["token"][0]
    orgs.post("/api/v1/orgs/invites/accept", json={"token": token}, headers=bearer(second_tokens))

    listing = orgs.get("/api/v1/auth/orgs", headers=bearer(second_tokens)).json()
    assert len(listing["items"]) == 2

    switched = orgs.post(
        f"/api/v1/auth/orgs/{first['org_id']}/switch", headers=bearer(second_tokens)
    )
    assert switched.status_code == 200
    claims = jwt.decode(
        switched.json()["access_token"],
        key=jwt.PyJWK.from_dict(orgs.get("/api/v1/auth/jwks").json()["keys"][0]).key,
        algorithms=["RS256"],
        issuer="gidromonitor/auth",
    )
    assert claims["org"] == first["org_id"]
    assert claims["role"] == "viewer"


def test_8_switch_to_foreign_org_403(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    foreign = str(uuid.uuid4())
    response = orgs.post(f"/api/v1/auth/orgs/{foreign}/switch", headers=bearer(tokens))
    assert response.status_code == 403


def test_9_garbage_token_401(orgs: httpx.Client) -> None:
    response = orgs.get("/api/v1/orgs", headers={"Authorization": "Bearer not.a.jwt"})
    assert response.status_code == 401


def test_10_verify_email_flow_dir_transport(orgs: httpx.Client) -> None:
    """B1: подтверждение e-mail без SMTP — письмо файлом в var/outbox."""
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])

    me_before = orgs.get("/api/v1/users/me", headers=bearer(tokens)).json()
    assert me_before["email_verified"] is False

    request = orgs.post("/api/v1/auth/verify-email/request", headers=bearer(tokens))
    assert request.status_code == 202
    token = _extract_token_from_outbox(org["email"])

    confirm = orgs.post("/api/v1/auth/verify-email/confirm", json={"token": token})
    assert confirm.status_code == 200

    me_after = orgs.get("/api/v1/users/me", headers=bearer(tokens)).json()
    assert me_after["email_verified"] is True


def test_11_password_reset_flow(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    login(orgs, org["email"], org["password"])  # активная сессия

    assert orgs.post(
        "/api/v1/auth/password-reset/request", json={"email": org["email"]}
    ).status_code == 202
    token = _extract_token_from_outbox(org["email"])

    confirm = orgs.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": token, "new_password": "NewPass456"},
    )
    assert confirm.status_code == 200

    assert (
        orgs.post(
            "/api/v1/auth/login", json={"email": org["email"], "password": "Passw0rd123"}
        ).status_code
        == 401
    )
    assert (
        orgs.post(
            "/api/v1/auth/login", json={"email": org["email"], "password": "NewPass456"}
        ).status_code
        == 200
    )


def test_12_password_reset_unknown_email_202(orgs: httpx.Client) -> None:
    """Ответ 202 всегда — не раскрываем существование адреса."""
    response = orgs.post(
        "/api/v1/auth/password-reset/request", json={"email": "nobody@example.com"}
    )
    assert response.status_code == 202


def test_13_refresh_preserves_switched_org(orgs: httpx.Client) -> None:
    first = register_org(orgs)
    first_tokens = login(orgs, first["email"], first["password"])
    second = register_org(orgs, org_name="Организация Б")
    second_tokens = login(orgs, second["email"], second["password"])

    invite = orgs.post(
        "/api/v1/orgs/invites",
        json={"email": second["email"], "role": "viewer"},
        headers=bearer(first_tokens),
    ).json()
    token = parse_qs(urlparse(invite["url"]).query)["token"][0]
    orgs.post("/api/v1/orgs/invites/accept", json={"token": token}, headers=bearer(second_tokens))
    orgs.post(f"/api/v1/auth/orgs/{first['org_id']}/switch", headers=bearer(second_tokens))

    refreshed = orgs.post(
        "/api/v1/auth/refresh", json={"refresh_token": second_tokens["refresh_token"]}
    ).json()
    claims = jwt.decode(
        refreshed["access_token"],
        key=jwt.PyJWK.from_dict(orgs.get("/api/v1/auth/jwks").json()["keys"][0]).key,
        algorithms=["RS256"],
        issuer="gidromonitor/auth",
    )
    assert claims["org"] == first["org_id"]


# ---------- B2: аудит входа и переключения организации ----------


def test_14_login_written_to_org_audit(orgs: httpx.Client) -> None:
    org = register_org(orgs)
    login(orgs, org["email"], org["password"])
    audit = orgs.get(
        "/api/v1/orgs/audit", headers=bearer(login(orgs, org["email"], org["password"]))
    ).json()["items"]
    assert any(item["action"] == "auth.login" for item in audit)


def test_15_switch_org_written_to_target_audit(orgs: httpx.Client) -> None:
    first = register_org(orgs)
    first_tokens = login(orgs, first["email"], first["password"])
    second = register_org(orgs, org_name="Организация В")
    second_tokens = login(orgs, second["email"], second["password"])
    invite = orgs.post(
        "/api/v1/orgs/invites",
        json={"email": second["email"], "role": "viewer"},
        headers=bearer(first_tokens),
    ).json()
    token = parse_qs(urlparse(invite["url"]).query)["token"][0]
    orgs.post("/api/v1/orgs/invites/accept", json={"token": token}, headers=bearer(second_tokens))

    tokens_in_first = orgs.post(
        f"/api/v1/auth/orgs/{first['org_id']}/switch", headers=bearer(second_tokens)
    ).json()
    del tokens_in_first  # второй пользователь — viewer; журнал читает владелец (B7)
    audit = orgs.get("/api/v1/orgs/audit", headers=bearer(first_tokens)).json()["items"]
    assert any(item["action"] == "auth.switch_org" for item in audit)


def test_16_operator_login_written_to_platform_audit(orgs: httpx.Client) -> None:
    """B3: оператор платформы без организации — вход пишется в platform_audit."""
    register_org(orgs)  # фоновая организация
    with owner_psql() as conn, conn.cursor() as cur:
        from services.orgs.security import hash_password

        cur.execute(
            "INSERT INTO orgs.users (email, password_hash, name, is_operator, email_verified_at) "
            "VALUES (%s, %s, %s, true, now())",
            ("op-audit@example.com", hash_password("Oper1234"), "Оператор Аудита"),
        )
        conn.commit()
    login(orgs, "op-audit@example.com", "Oper1234")
    with owner_psql() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM orgs.platform_audit WHERE action = 'operator.login'"
        )
        assert cur.fetchone()[0] >= 1
