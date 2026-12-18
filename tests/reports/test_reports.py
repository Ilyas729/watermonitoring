"""Тесты сервиса отчётов: очередь, воркер, идемпотентность, квоты,
PDF/XLSX-рендеры, доступ к файлам и аудит."""
from __future__ import annotations

import time
from datetime import UTC, timedelta
from pathlib import Path

import httpx
import pytest
from openpyxl import load_workbook

from tests.conftest import bearer, create_station, login, register_org

pytestmark = pytest.mark.reports

PARAMS = [
    {"code": "temp", "unit": "°C", "min_value": -5.0, "max_value": 40.0},
    {"code": "ph", "unit": "ед. pH", "min_value": 0.0, "max_value": 14.0},
]


@pytest.fixture()
def report_fixture(orgs: httpx.Client, equipment: httpx.Client) -> dict:
    org = register_org(orgs)
    tokens = login(orgs, org["email"], org["password"])
    station = create_station(equipment, tokens)
    return {"org": org, "tokens": tokens, "station": station}


def _fake_telemetry_client(monkeypatch, station_id: str) -> None:
    """Подмена внутреннего клиента телеметрии предсказуемыми данными.

    Воркер отчётов работает в процессе тестов (uvicorn-поток), поэтому
    monkeypatch модуля data_client действует и на него. Ревизия 3: фейк
    отдаёт ещё правила (линии норматива), события (лист «Превышения»,
    axvspan PDF) и QC-счётчики (§8/§11).
    """
    from datetime import datetime as dt

    from services.reports import data_client

    class FakeTelemetry:
        def series(self, station_id, t_from, t_to, codes=None, max_points=2000, include_sandbox=False) -> dict:
            base = dt.now(UTC) - timedelta(hours=24)
            points = [
                {"ts": (base + timedelta(minutes=i)).isoformat(), "v": 10 + i * 0.01}
                for i in range(100)
            ]
            return {
                "station_id": station_id,
                "from": t_from,
                "to": t_to,
                "series": [
                    {"code": "temp", "unit": "°C", "bucket_s": 0, "raw_points": 100, "points": points},
                    {"code": "ph", "unit": "ед. pH", "bucket_s": 0, "raw_points": 100, "points": points},
                ],
            }

        def gaps(self, station_id, t_from, t_to, include_sandbox=False) -> dict:
            hole_start = dt.now(UTC) - timedelta(hours=10)
            return {
                "station_id": station_id,
                "items": [
                    {
                        "code": "temp",
                        "unit": "°C",
                        "expected_interval_s": 60,
                        "gaps": [
                            {
                                "from": hole_start.isoformat(),
                                "to": (hole_start + timedelta(minutes=42)).isoformat(),
                                "duration_s": 2520,
                                "missing_est": 41,
                            }
                        ],
                    },
                    {"code": "ph", "unit": "ед. pH", "expected_interval_s": 60, "gaps": []},
                ],
            }

        def completeness(self, station_id, t_from, t_to, include_sandbox=False) -> dict:
            return {
                "window_from": t_from,
                "window_to": t_to,
                "active_window": {"from": t_from, "to": t_to, "seconds": 86400},
                "items": [
                    {"code": "temp", "unit": "°C", "expected": 1440, "received": 1380,
                     "completeness": 0.9583, "degenerate_full": False},
                    {"code": "ph", "unit": "ед. pH", "expected": 1440, "received": 1440,
                     "completeness": 1.0, "degenerate_full": True},
                ],
            }

        def rules(self, station_id) -> list[dict]:
            return [
                {"id": "r-1", "param_code": "ph", "op": "between",
                 "value_low": 6.0, "value_high": 9.0, "duration_sec": 180, "enabled": True},
            ]

        def events(self, station_id, t_from, t_to) -> list[dict]:
            base = dt.now(UTC) - timedelta(hours=24)
            return [
                {
                    "id": "e-1", "station_id": station_id, "rule_id": "r-1",
                    "param_code": "ph", "unit": "ед. pH", "op": "between",
                    "side": "above", "norm_low": 6.0, "norm_high": 9.0,
                    "opened_at": (base + timedelta(minutes=30)).isoformat(),
                    "closed_at": (base + timedelta(minutes=90)).isoformat(),
                    "close_reason": "возврат к норме",
                    "extremum_min": 10.0, "extremum_max": 10.99,
                    "exceed_seconds": 3600,
                    "last_ts": (base + timedelta(minutes=89)).isoformat(),
                    "last_value": 10.9,
                    "ack_by": None, "ack_at": None, "ack_note": None,
                }
            ]

        def qc_counters(self, station_id, t_from, t_to, include_sandbox=False) -> list[dict]:
            return [
                {"code": "temp", "unit": "°C", "ok": 1375, "out_of_range": 5},
                {"code": "ph", "unit": "ед. pH", "ok": 1440, "out_of_range": 0},
            ]

        def corrections(self, station_id, t_from, t_to) -> list[dict]:
            """Коррекции для столбца «Статус» (B4): одна точка temp исправлена."""
            base = dt.now(UTC) - timedelta(hours=24)
            return [
                {"param_code": "temp", "ts": (base + timedelta(minutes=30)).isoformat(),
                 "reason": "калибровка"},
            ]

    monkeypatch.setattr(data_client, "TelemetryClient", lambda *a, **k: FakeTelemetry())


def _create_job(reports: httpx.Client, tokens: dict, kind: str, params: dict) -> httpx.Response:
    return reports.post(
        "/api/v1/reports", json={"kind": kind, "params": params}, headers=bearer(tokens)
    )


def _drain(reports: httpx.Client, tokens: dict, job_id: str, max_seconds: float = 30) -> dict:
    """Ждёт терминального статуса задания; воркер крутится в соседнем потоке."""
    deadline = time.monotonic() + max_seconds
    job = None
    while time.monotonic() < deadline:
        job = reports.get(f"/api/v1/reports/{job_id}", headers=bearer(tokens)).json()
        if job["status"] in {"done", "failed"}:
            return job
        time.sleep(0.5)
    return job or {}


def test_1_create_job_validates_params(report_fixture: dict, reports: httpx.Client) -> None:
    response = _create_job(
        reports, report_fixture["tokens"], "pdf_station_daily",
        {"station_id": report_fixture["station"]["id"]},  # нет date
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "bad_params"


def test_2_create_job_queued(report_fixture: dict, reports: httpx.Client) -> None:
    response = _create_job(
        reports, report_fixture["tokens"], "pdf_station_daily",
        {"station_id": report_fixture["station"]["id"], "date": "2026-12-17"},
    )
    assert response.status_code == 202
    assert response.json()["status"] == "queued"


def test_3_create_job_idempotent(report_fixture: dict, reports: httpx.Client) -> None:
    """Двойное нажатие не создаёт второе задание и не расходует квоту (§11)."""
    params = {"station_id": report_fixture["station"]["id"], "date": "2026-12-17"}
    first = _create_job(reports, report_fixture["tokens"], "pdf_station_daily", params)
    second = _create_job(reports, report_fixture["tokens"], "pdf_station_daily", params)
    assert first.status_code == 202 and second.status_code == 202
    assert first.json()["id"] == second.json()["id"]

    listing = reports.get("/api/v1/reports", headers=bearer(report_fixture["tokens"])).json()
    same = [
        job for job in listing
        if job["kind"] == "pdf_station_daily" and job["params"].get("date") == "2026-12-17"
    ]
    assert len(same) == 1


def test_4_pdf_station_daily_rendered(
    report_fixture: dict, reports: httpx.Client, monkeypatch
) -> None:
    _fake_telemetry_client(monkeypatch, report_fixture["station"]["id"])
    job = _create_job(
        reports, report_fixture["tokens"], "pdf_station_daily",
        {"station_id": report_fixture["station"]["id"], "date": "2026-12-17"},
    ).json()
    result = _drain(reports, report_fixture["tokens"], job["id"])
    assert result["status"] == "done", result.get("error")

    download = reports.get(
        f"/api/v1/reports/{job['id']}/download", headers=bearer(report_fixture["tokens"])
    )
    assert download.status_code == 200
    if download.headers["content-type"].startswith("application/pdf"):
        assert download.content[:5] == b"%PDF-"


def test_5_pdf_html_fallback_without_weasyprint(
    report_fixture: dict, reports: httpx.Client, monkeypatch
) -> None:
    from services.reports.renderers import pdf as pdf_renderer

    if not hasattr(pdf_renderer, "html_to_pdf"):
        pytest.skip("рендер уже без WeasyPrint")
    monkeypatch.setattr(pdf_renderer, "html_to_pdf", lambda html: None)
    _fake_telemetry_client(monkeypatch, report_fixture["station"]["id"])
    job = _create_job(
        reports, report_fixture["tokens"], "pdf_station_period",
        {"station_id": report_fixture["station"]["id"],
         "t_from": "2026-12-10T00:00:00+00:00", "t_to": "2026-12-17T00:00:00+00:00"},
    ).json()
    result = _drain(reports, report_fixture["tokens"], job["id"])
    assert result["status"] == "done"
    assert (result.get("error") or "").startswith("NOTE:")
    download = reports.get(
        f"/api/v1/reports/{job['id']}/download", headers=bearer(report_fixture["tokens"])
    )
    assert download.status_code == 200
    assert b"<html" in download.content[:512].lower()


def test_6_xlsx_series_rendered(
    report_fixture: dict, reports: httpx.Client, monkeypatch, tmp_path: Path
) -> None:
    """§11 (ревизия 3): листы «Часовые агрегаты», «Превышения» — из событий
    по НОРМАТИВАМ (не из out_of_range), «Полнота» + QC-колонка. Фейк отдаёт
    одно событие ph выше норматива 6–9 и QC temp = 5 выбросов."""
    _fake_telemetry_client(monkeypatch, report_fixture["station"]["id"])
    job = _create_job(
        reports, report_fixture["tokens"], "xlsx_series",
        {"station_id": report_fixture["station"]["id"],
         "t_from": "2026-12-10T00:00:00+00:00", "t_to": "2026-12-17T00:00:00+00:00"},
    ).json()
    result = _drain(reports, report_fixture["tokens"], job["id"])
    assert result["status"] == "done", result.get("error")

    download = reports.get(
        f"/api/v1/reports/{job['id']}/download", headers=bearer(report_fixture["tokens"])
    )
    path = tmp_path / "report.xlsx"
    path.write_bytes(download.content)
    workbook = load_workbook(path)
    assert workbook.sheetnames == ["Часовые агрегаты", "Превышения", "Полнота"]

    def columns(sheet_name: str) -> dict[str, list]:
        sheet = workbook[sheet_name]
        header = [cell.value for cell in sheet[4]]
        return {
            name: [row[i].value for row in sheet.iter_rows(min_row=5)]
            for i, name in enumerate(header)
        }

    # Часовые агрегаты: все 100 точек фейка вошли в часовые бакеты temp
    hourly = columns("Часовые агрегаты")
    temp_points = [n for code, n in zip(hourly["Параметр"], hourly["Точек"]) if code == "temp"]
    assert sum(temp_points) == 100

    # B4 (§11): столбец «Статус» — бакет с коррекцией temp помечен
    # «исправлено» (фак к отдаёт одну коррекцию в первый час), остальные —
    # «зафиксировано без правки».
    statuses = hourly["Статус"]
    assert statuses.count("исправлено") == 1
    assert all(
        s == "зафиксировано без правки" for s in statuses if s != "исправлено"
    )

    # Превышения: строки из СОБЫТИЙ по нормативам — ph выше 6–9,
    # экстремум/отклонение из снимка события; temp в превышениях отсутствует
    exceed = columns("Превышения")
    ph_rows = [i for i, code in enumerate(exceed["Параметр"]) if code == "ph"]
    assert len(ph_rows) == 1
    row = ph_rows[0]
    assert exceed["Экстремум"][row] > 10.9
    assert exceed["Отклонение"][row] > 1.9
    assert exceed["Норматив"][row] == "6–9"
    assert exceed["Сторона"][row] == "выше норматива"
    assert not [c for c in exceed["Параметр"] if c == "temp"]

    # Полнота: temp 1380/1440 ≈ 95.8 %; QC-колонка — вне диапазона 5
    full = columns("Полнота")
    temp_i = full["Параметр"].index("temp")
    assert full["Ожидалось"][temp_i] == 1440
    assert full["Получено"][temp_i] == 1380
    assert abs(full["Полнота, %"][temp_i] - 95.8) < 0.1
    assert full["Вне диапазона (QC)"][temp_i] == 5


def test_7_download_cross_org_404(
    report_fixture: dict, orgs: httpx.Client, reports: httpx.Client, monkeypatch
) -> None:
    _fake_telemetry_client(monkeypatch, report_fixture["station"]["id"])
    job = _create_job(
        reports, report_fixture["tokens"], "pdf_station_daily",
        {"station_id": report_fixture["station"]["id"], "date": "2026-12-16"},
    ).json()
    _drain(reports, report_fixture["tokens"], job["id"])

    other = register_org(orgs)
    other_tokens = login(orgs, other["email"], other["password"])
    response = reports.get(
        f"/api/v1/reports/{job['id']}/download", headers=bearer(other_tokens)
    )
    assert response.status_code == 404


def test_8_reports_quota_free_5_per_month(
    orgs: httpx.Client, equipment: httpx.Client, reports: httpx.Client, monkeypatch
) -> None:
    org = register_org(orgs, tariff="free")
    tokens = login(orgs, org["email"], org["password"])
    station = create_station(equipment, tokens)
    _fake_telemetry_client(monkeypatch, station["id"])

    # 5 допустимых заданий: различные даты/типы.
    for index in range(5):
        response = _create_job(
            reports, tokens, "pdf_station_daily",
            {"station_id": station["id"], "date": f"2026-12-1{index}"},
        )
        assert response.status_code == 202, response.text
    sixth = _create_job(
        reports, tokens, "pdf_station_daily",
        {"station_id": station["id"], "date": "2026-12-17"},
    )
    assert sixth.status_code == 409
    assert sixth.json()["error"]["code"] == "quota_exceeded"


def test_9_reports_quota_pro_unlimited(
    orgs: httpx.Client, equipment: httpx.Client, reports: httpx.Client, monkeypatch
) -> None:
    org = register_org(orgs, tariff="pro")
    tokens = login(orgs, org["email"], org["password"])
    station = create_station(equipment, tokens)
    _fake_telemetry_client(monkeypatch, station["id"])
    for index in range(7):
        response = _create_job(
            reports, tokens, "pdf_station_daily",
            {"station_id": station["id"], "date": f"2026-12-1{index}"},
        )
        assert response.status_code == 202, response.text


def test_10_create_and_download_audited(
    report_fixture: dict, reports: httpx.Client, orgs: httpx.Client, monkeypatch
) -> None:
    _fake_telemetry_client(monkeypatch, report_fixture["station"]["id"])
    job = _create_job(
        reports, report_fixture["tokens"], "pdf_station_daily",
        {"station_id": report_fixture["station"]["id"], "date": "2026-12-15"},
    ).json()
    _drain(reports, report_fixture["tokens"], job["id"])
    reports.get(
        f"/api/v1/reports/{job['id']}/download", headers=bearer(report_fixture["tokens"])
    )
    audit = orgs.get(
        "/api/v1/orgs/audit", headers=bearer(report_fixture["tokens"])
    ).json()["items"]
    actions = {item["action"] for item in audit}
    assert "report.create" in actions
    assert "report.download" in actions
    report_entries = [item for item in audit if item["service"] == "reports"]
    assert report_entries, "аудит отчётов агрегируется из схемы reports"


def test_11_job_fails_with_recorded_error(
    report_fixture: dict, reports: httpx.Client, monkeypatch
) -> None:
    """Сбой сбора данных фиксируется в задании, воркер продолжает работу."""
    from services.reports import data_client

    class BrokenTelemetry:
        def series(self, *args, **kwargs):
            raise RuntimeError("телеметрия недоступна")

        def gaps(self, *args, **kwargs):
            raise RuntimeError("телеметрия недоступна")

        def completeness(self, *args, **kwargs):
            raise RuntimeError("телеметрия недоступна")

        def rules(self, *args, **kwargs):
            raise RuntimeError("телеметрия недоступна")

        def events(self, *args, **kwargs):
            raise RuntimeError("телеметрия недоступна")

        def qc_counters(self, *args, **kwargs):
            raise RuntimeError("телеметрия недоступна")

    monkeypatch.setattr(data_client, "TelemetryClient", lambda *a, **k: BrokenTelemetry())
    job = _create_job(
        reports, report_fixture["tokens"], "pdf_station_daily",
        {"station_id": report_fixture["station"]["id"], "date": "2026-12-14"},
    ).json()
    result = _drain(reports, report_fixture["tokens"], job["id"], max_seconds=45)
    assert result["status"] == "failed"
    assert result["error"]


def test_12_chart_draws_normative_lines_and_episodes() -> None:
    """§11: линия норматива пунктиром (between — обе границы, gte — нижняя),
    эпизоды — axvspan; рендер не падает на правилах без границ."""
    from datetime import datetime as dt

    from services.reports.renderers import pdf as pdf_renderer

    base = dt.now(UTC)
    series_item = {
        "code": "ph",
        "unit": "ед. pH",
        "points": [
            {"ts": (base + timedelta(minutes=i)).isoformat(), "v": 7.4 + 0.01 * i}
            for i in range(30)
        ],
    }
    between = {"op": "between", "value_low": 6.0, "value_high": 9.0}
    gte = {"op": "gte", "value_low": 6.0, "value_high": None}
    episode = {
        "opened_at": (base + timedelta(minutes=10)).isoformat(),
        "closed_at": (base + timedelta(minutes=20)).isoformat(),
    }

    for rule in (between, gte, None):
        uri = pdf_renderer.chart_png(series_item, "ph, ед. pH", rule=rule, episodes=[episode])
        assert uri.startswith("data:image/png;base64,")
        assert len(uri) > 1000


def test_13_xlsx_include_sandbox_flag_passed_to_telemetry(
    report_fixture: dict, reports: httpx.Client, monkeypatch
) -> None:
    """B2/B4 (§6/§16, ревизия 5): флаг «включить данные песочницы» в форме
    XLSX-round-trip-ится в параметрах задания и доходит до ВСЕХ выборок
    телеметрии (series/completeness/qc); по умолчанию — False."""
    seen: dict[str, list[bool]] = {}

    from datetime import datetime as dt

    from services.reports import data_client

    class RecordingTelemetry:
        def __init__(self) -> None:
            self._base = dt.now(UTC) - timedelta(hours=2)

        def series(self, station_id, t_from, t_to, codes=None, max_points=2000, include_sandbox=False):
            seen.setdefault("series", []).append(include_sandbox)
            points = [
                {"ts": (self._base + timedelta(minutes=i)).isoformat(), "v": 7.0 + 0.01 * i}
                for i in range(30)
            ]
            return {
                "station_id": station_id,
                "from": t_from,
                "to": t_to,
                "series": [
                    {"code": "temp", "unit": "°C", "bucket_s": 0, "raw_points": 30, "points": points},
                ],
            }

        def completeness(self, station_id, t_from, t_to, include_sandbox=False):
            seen.setdefault("completeness", []).append(include_sandbox)
            return {
                "window_from": t_from,
                "window_to": t_to,
                "active_window": {"from": t_from, "to": t_to, "seconds": 7200},
                "items": [
                    {"code": "temp", "unit": "°C", "expected": 120, "received": 30,
                     "completeness": 0.25, "degenerate_full": False},
                ],
            }

        def events(self, station_id, t_from, t_to):
            return []

        def qc_counters(self, station_id, t_from, t_to, include_sandbox=False):
            seen.setdefault("qc", []).append(include_sandbox)
            return [{"code": "temp", "unit": "°C", "ok": 30, "out_of_range": 0}]

        def corrections(self, station_id, t_from, t_to):
            seen.setdefault("corrections", []).append(True)
            return []

    monkeypatch.setattr(data_client, "TelemetryClient", lambda *a, **k: RecordingTelemetry())

    window = {
        "station_id": report_fixture["station"]["id"],
        "t_from": "2026-12-10T00:00:00+00:00",
        "t_to": "2026-12-11T00:00:00+00:00",
    }

    # 1) по умолчанию: флаг не включён — выборки идут device-only
    job = _create_job(reports, report_fixture["tokens"], "xlsx_series", window).json()
    result = _drain(reports, report_fixture["tokens"], job["id"])
    assert result["status"] == "done", result.get("error")
    assert result["params"]["include_sandbox"] is False
    assert seen["series"] == [False]
    assert seen["completeness"] == [False]
    assert seen["qc"] == [False]
    assert seen["corrections"] == [True]  # коррекции запрашиваются всегда (B4)

    seen.clear()

    # 2) с флагом: все выборки получают include_sandbox=True (§6)
    flagged = _create_job(
        reports, report_fixture["tokens"], "xlsx_series", {**window, "include_sandbox": True}
    ).json()
    result2 = _drain(reports, report_fixture["tokens"], flagged["id"])
    assert result2["status"] == "done", result2.get("error")
    assert result2["params"]["include_sandbox"] is True
    assert seen["series"] == [True]
    assert seen["completeness"] == [True]
    assert seen["qc"] == [True]
