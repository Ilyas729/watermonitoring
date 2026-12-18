#!/usr/bin/env python3
"""Локальный сквозной smoke: сервисы уже должны быть запущены (manage.py dev).

Сценарий: health/ready всех сервисов -> JWKS -> логин демо-пользователя ->
сводка -> станции -> ряд -> отчёт -> ожидание PDF -> скачивание.
Выход: код 0 — успех; печать шагов и таймингов.

Запуск: python tools/smoke/local_smoke.py
"""
from __future__ import annotations

import sys
import time

import httpx

BASE = {
    "orgs": "http://127.0.0.1:8000",       # идентичность (auth слит в orgs)
    "equipment": "http://127.0.0.1:8001",  # станции и ключи устройств
    "telemetry": "http://127.0.0.1:8002",
    "reports": "http://127.0.0.1:8003",
}
DEMO_EMAIL = "demo@gidro.ru"
DEMO_PASSWORD = "Demo1234"

failures = 0


def step(name: str) -> None:
    print(f"== {name}")


def check(name: str, condition: bool, detail: str = "") -> None:
    global failures
    mark = "OK" if condition else "FAIL"
    print(f"  [{mark}] {name}{(' — ' + detail) if detail else ''}")
    if not condition:
        failures += 1


def main() -> int:
    client = httpx.Client(timeout=30)

    step("Health/ready всех сервисов")
    for name, base in BASE.items():
        health = client.get(f"{base}/health")
        ready = client.get(f"{base}/ready")
        check(f"{name} /health", health.status_code == 200, health.text[:60])
        check(f"{name} /ready", ready.status_code == 200, ready.text[:60])

    step("JWKS доступен (orgs)")
    jwks = client.get(f"{BASE['orgs']}/api/v1/auth/jwks")
    check("jwks", jwks.status_code == 200 and len(jwks.json()["keys"]) >= 1)

    step("Метрики всех сервисов")
    for name, base in BASE.items():
        metrics = client.get(f"{base}/metrics")
        check(f"{name} /metrics", metrics.status_code == 200 and "platform_http_requests_total" in metrics.text)

    step("Логин демо-пользователя")
    login = client.post(
        f"{BASE['orgs']}/api/v1/auth/login",
        json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD},
    )
    check("логин", login.status_code == 200)
    tokens = login.json()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    check("организация в токене", tokens["org"] is not None and tokens["org"]["tariff"] == "pro")

    step("Сводка организации")
    summary = client.get(f"{BASE['telemetry']}/api/v1/telemetry/summary", headers=headers)
    check("сводка", summary.status_code == 200 and summary.json()["stations_total"] >= 6,
          f"станций: {summary.json().get('stations_total')}, точек 24ч: {summary.json().get('points_24h')}")

    step("Станции (equipment)")
    stations = client.get(f"{BASE['equipment']}/api/v1/stations", headers=headers)
    check("список станций", stations.status_code == 200 and len(stations.json()) >= 6)
    station = stations.json()[0]

    step("Ключи станции (device_keys, B6)")
    keys = client.get(f"{BASE['equipment']}/api/v1/stations/{station['id']}/keys", headers=headers)
    check("список ключей", keys.status_code == 200 and len(keys.json()) >= 1)

    step("Ряд за 24 ч (лимит 2000/параметр)")
    t_to = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    t_from = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 86400))
    series = client.get(
        f"{BASE['telemetry']}/api/v1/telemetry/stations/{station['id']}/series?t_from={t_from}&t_to={t_to}",
        headers=headers,
    )
    check("ряд", series.status_code == 200)
    for item in series.json()["series"]:
        check(
            f"лимит {item['code']} ({item['raw_points']} точек, бакет {item['bucket_s']} c)",
            len(item["points"]) <= 2000,
        )

    step("Билет SSE-потока")
    ticket = client.post(
        f"{BASE['orgs']}/api/v1/auth/stream-ticket",
        json={"station_id": station["id"], "codes": ["temp"]},
        headers=headers,
    )
    check("билет", ticket.status_code == 200 and ticket.json()["ticket"].count(".") == 2)

    step("План и потребление (B4)")
    usage = client.get(f"{BASE['orgs']}/api/v1/orgs/usage", headers=headers)
    check("usage", usage.status_code == 200 and usage.json()["plan"] == "pro"
          and usage.json()["limits"]["stations"] == 20, usage.text[:80])

    step("Сводный аудит (B5)")
    audit = client.get(f"{BASE['orgs']}/api/v1/orgs/audit?limit=10", headers=headers)
    check("audit", audit.status_code == 200 and audit.json()["total"] >= 1)
    audit_csv = client.get(f"{BASE['orgs']}/api/v1/orgs/audit/export", headers=headers)
    check("audit csv", audit_csv.status_code == 200 and "Время (МСК)" in audit_csv.text[:200])

    step("Отчёт: суточный PDF")
    today = time.strftime("%Y-%m-%d")
    job = client.post(
        f"{BASE['reports']}/api/v1/reports",
        json={"kind": "pdf_station_daily", "params": {"station_id": station["id"], "date": today}},
        headers=headers,
    )
    check("задание поставлено", job.status_code == 202, job.text[:80])
    job_id = job.json()["id"]

    status = "queued"
    for _ in range(60):
        status = client.get(f"{BASE['reports']}/api/v1/reports/{job_id}", headers=headers).json()["status"]
        if status in {"done", "failed"}:
            break
        time.sleep(1)
    check("отчёт готов", status == "done", f"статус: {status}")

    download = client.get(f"{BASE['reports']}/api/v1/reports/{job_id}/download", headers=headers)
    is_pdf = download.content[:5] == b"%PDF-"
    check("PDF валиден", is_pdf, f"{len(download.content)} байт")
    if not is_pdf and download.status_code == 200:
        print(f"  NOTE: получен HTML-фолбэк (WeasyPrint недоступен): {download.headers.get('content-type')}")

    print()
    if failures:
        print(f"SMOKE: FAILED ({failures} проверок)")
        return 1
    print("SMOKE: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
