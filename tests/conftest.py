"""Общие фикстуры тестов: тестовая БД (миграции с нуля) и РЕАЛЬНЫЕ сервисы.

Сервисы поднимаются uvicorn-серверами на локальных портах (8190-8193) —
внутренние вызовы equipment/telemetry/orgs идут по HTTP как в бою, что даёт
честную матрицу ролей и сквозные сценарии (B7).

Тестовая база пересоздаётся и мигрируется с нуля на каждый прогон —
это же проверяет критерий C7 (BASELINE §6).

Ревизия 5 (BASELINE §22 п. 31, A1/A2):
- единый источник истины: тесты берут URL только отсюда (ORG_URL, ...,
  REPORTS_WORKER_DATABASE_URL, PLATFORM_APP_URL, ADMIN_URL) либо из
  os.environ после load_env(); литеральные пароли в тестах запрещены;
- ADMIN_URL — из PYTEST_ADMIN_URL/DATABASE_ADMIN_URL после load_env();
  при отсутствии — падение с внятным сообщением, заглушка не подставляется;
- ensure_platform() синхронизирует пароли всех семи ролей при каждом
  вызове (идемпотентный ALTER ROLE) — прогон тестов не расходится с .env;
- после полного прогона фикстура database() проверяет регрессию: каждая
  из семи ролей подключается СВОИМ паролем из .env (SELECT 1).
"""
from __future__ import annotations

import os
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ---------- Тестовое окружение (до импорта сервисов) ----------

TEST_DB = os.environ.get("PYTEST_DB_NAME", "platform_test")

# Пароли ролей берутся из .env (создан init-env'ом) ПОСЛЕ load_env();
# при отсутствии .env (CI-матрица) — дефолты .env.example. ensure_platform()
# ниже делает ALTER ROLE с этими же значениями, поэтому роли кластера
# всегда соответствуют .env — на свежем и на существующем alike.
from common.settings import load_env  # noqa: E402

load_env()

ROLE_DEFAULTS = {
    "PLATFORM_OWNER_PASSWORD": "owner-local",
    "PLATFORM_APP_PASSWORD": "app-local",
    "ORGS_APP_PASSWORD": "orgs-local",
    "EQUIPMENT_APP_PASSWORD": "equipment-local",
    "TELEMETRY_APP_PASSWORD": "telemetry-local",
    "REPORTS_APP_PASSWORD": "reports-local",
    "REPORTS_WORKER_PASSWORD": "reports-worker-local",
}

# Прикладная роль -> переменная с паролем (для role_passwords_from_env).
ROLE_VARS = {
    "orgs_app": "ORGS_APP_PASSWORD",
    "equipment_app": "EQUIPMENT_APP_PASSWORD",
    "telemetry_app": "TELEMETRY_APP_PASSWORD",
    "reports_app": "REPORTS_APP_PASSWORD",
    "reports_worker": "REPORTS_WORKER_PASSWORD",
}


def env_password(var: str) -> str:
    """Пароль из .env (после load_env) либо дефолт .env.example."""
    return os.environ.get(var) or ROLE_DEFAULTS[var]


def role_passwords_from_env() -> dict[str, str]:
    """Пароли пяти прикладных ролей из .env/дефолтов — для ensure_platform."""
    return {role: env_password(var) for role, var in ROLE_VARS.items()}


def _admin_url() -> str:
    """Административное подключение: PYTEST_ADMIN_URL (CI) или
    DATABASE_ADMIN_URL из .env (A2: ревизия 5). Заглушка не подставляется:
    при отсутствии — падение с внятным сообщением."""
    url = os.environ.get("PYTEST_ADMIN_URL") or os.environ.get("DATABASE_ADMIN_URL")
    if not url:
        raise RuntimeError(
            "Не задан PYTEST_ADMIN_URL/DATABASE_ADMIN_URL. Создайте .env "
            "(python manage.py init-env; вписать реальный пароль postgres в "
            "DATABASE_ADMIN_URL) или задайте PYTEST_ADMIN_URL (CI). "
            "Пароль-заглушка не подставляется (BASELINE §22 п. 31, A2)."
        )
    return url


ADMIN_URL = _admin_url()
host_port = ADMIN_URL.split("@")[1].split("/")[0]


def _role_url(role: str, var: str) -> str:
    password = env_password(var)
    return f"postgresql+psycopg://{role}:{password}@{host_port}/{TEST_DB}"


ORG_URL = _role_url("orgs_app", "ORGS_APP_PASSWORD")
EQUIPMENT_URL = _role_url("equipment_app", "EQUIPMENT_APP_PASSWORD")
TELEMETRY_URL = _role_url("telemetry_app", "TELEMETRY_APP_PASSWORD")
REPORTS_URL = _role_url("reports_app", "REPORTS_APP_PASSWORD")
OWNER_URL = _role_url("platform_owner", "PLATFORM_OWNER_PASSWORD")
PLATFORM_APP_URL = _role_url("platform_app", "PLATFORM_APP_PASSWORD")
REPORTS_WORKER_DATABASE_URL = _role_url("reports_worker", "REPORTS_WORKER_PASSWORD")


def url_for_db(url: str, db_name: str) -> str:
    """Тот же URL, но к другой базе (тесты бэкапа/сида в отдельной БД)."""
    return url.rsplit("/", 1)[0] + "/" + db_name

def url_as_psycopg(url: str) -> str:
    """psycopg-форма (без +psycopg) для psycopg.connect."""
    return url.replace("postgresql+psycopg://", "postgresql://")


ORGS_PORT = int(os.environ.get("TEST_ORGS_PORT", "8190"))
EQUIPMENT_PORT = int(os.environ.get("TEST_EQUIPMENT_PORT", "8191"))
TELEMETRY_PORT = int(os.environ.get("TEST_TELEMETRY_PORT", "8192"))
REPORTS_PORT = int(os.environ.get("TEST_REPORTS_PORT", "8193"))

ORGS_BASE = f"http://127.0.0.1:{ORGS_PORT}"
EQUIPMENT_BASE = f"http://127.0.0.1:{EQUIPMENT_PORT}"
TELEMETRY_BASE = f"http://127.0.0.1:{TELEMETRY_PORT}"
REPORTS_BASE = f"http://127.0.0.1:{REPORTS_PORT}"

os.environ.update(
    {
        "DATABASE_ADMIN_URL": ADMIN_URL,
        "ORGS_DATABASE_URL": ORG_URL,
        "EQUIPMENT_DATABASE_URL": EQUIPMENT_URL,
        "TELEMETRY_DATABASE_URL": TELEMETRY_URL,
        "REPORTS_DATABASE_URL": REPORTS_URL,
        "REPORTS_WORKER_DATABASE_URL": REPORTS_WORKER_DATABASE_URL,
        "MIGRATE_DATABASE_URL": OWNER_URL,
        "INTERNAL_TOKEN": "test-internal-token",
        "ORGS_INTERNAL_URL": ORGS_BASE,
        "EQUIPMENT_INTERNAL_URL": EQUIPMENT_BASE,
        "TELEMETRY_INTERNAL_URL": TELEMETRY_BASE,
        "REPORTS_INTERNAL_URL": REPORTS_BASE,
        "EMAIL_TRANSPORT": "dir",
        "PORTAL_BASE_URL": "http://portal.test",
        "REPORTS_WORKER_ENABLED": "1",
        "TELEMETRY_RETENTION_ENABLED": "0",
        "SMTP_HOST": "127.0.0.1",
        "SMTP_PORT": "1025",
    }
)


def owner_psql():
    """Прямое подключение владельцем (служебные правки тестов: тарифы, время)."""
    import psycopg

    return psycopg.connect(url_as_psycopg(OWNER_URL))


def _roles_regression_check() -> None:
    """Регрессия A1 (после полного прогона): каждая из семи ролей подключается
    СВОИМ паролем из .env и выполняет SELECT 1. Ловит тесты, которые
    перезаписали пароли ролей в течение прогона."""
    import psycopg

    checks = (
        ("platform_owner", "PLATFORM_OWNER_PASSWORD", OWNER_URL),
        ("platform_app", "PLATFORM_APP_PASSWORD", PLATFORM_APP_URL),
        ("orgs_app", "ORGS_APP_PASSWORD", ORG_URL),
        ("equipment_app", "EQUIPMENT_APP_PASSWORD", EQUIPMENT_URL),
        ("telemetry_app", "TELEMETRY_APP_PASSWORD", TELEMETRY_URL),
        ("reports_app", "REPORTS_APP_PASSWORD", REPORTS_URL),
        ("reports_worker", "REPORTS_WORKER_PASSWORD", REPORTS_WORKER_DATABASE_URL),
    )
    failures = []
    for role, var, url in checks:
        password = env_password(var)
        expected = url_as_psycopg(url)
        assert password in expected, f"{var}: пароль не синхронизирован в {var}_URL"
        try:
            with psycopg.connect(expected) as conn, conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        except Exception as exc:  # noqa: BLE001 - собираем все семь, потом отчёт
            failures.append(f"{role}: {type(exc).__name__}: {exc}")
    if failures:
        raise AssertionError(
            "Регрессия A1: роли кластера не подключаются паролями из .env "
            "после прогона (пароль перезаписан тестом?):\n  "
            + "\n  ".join(failures)
        )


@pytest.fixture(scope="session", autouse=True)
def database() -> Iterator[None]:
    """Пересоздаёт тестовую БД (с нуля!) и применяет миграции — проверка C7.
    По завершении прогона — регрессия семи ролей (SELECT 1 паролем из .env)."""
    from tools.bootstrap import ensure_platform

    admin_engine = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin_engine.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)'))
    admin_engine.dispose()
    ensure_platform(
        ADMIN_URL,
        TEST_DB,
        env_password("PLATFORM_OWNER_PASSWORD"),
        env_password("PLATFORM_APP_PASSWORD"),
        role_passwords=role_passwords_from_env(),
    )

    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(cfg, "head")

    from services.orgs.tokens import generate_keypair

    engine = create_engine(OWNER_URL)
    with engine.begin() as conn:
        if conn.execute(text("SELECT count(*) FROM auth.keys WHERE active")).scalar_one() == 0:
            kid, private_pem, public_pem = generate_keypair()
            conn.execute(
                text(
                    "INSERT INTO auth.keys (kid, public_pem, private_pem, active) "
                    "VALUES (:kid, :pub, :pr, true)"
                ),
                {"kid": kid, "pub": public_pem, "pr": private_pem},
            )
    engine.dispose()
    yield
    _roles_regression_check()


@pytest.fixture(scope="session")
def services() -> Iterator[dict[str, str]]:
    """Поднимает 4 сервиса как реальные uvicorn-серверы (порты 8190-8193)."""
    import uvicorn

    from services.equipment.app import build_app as build_equipment
    from services.orgs.app import build_app as build_orgs
    from services.reports.app import build_app as build_reports
    from services.telemetry.app import build_app as build_telemetry

    def _server(build, port):
        return uvicorn.Server(uvicorn.Config(build(), host="127.0.0.1", port=port, log_level="warning"))

    servers = {
        "orgs": _server(build_orgs, ORGS_PORT),
        "equipment": _server(build_equipment, EQUIPMENT_PORT),
        "telemetry": _server(build_telemetry, TELEMETRY_PORT),
        "reports": _server(build_reports, REPORTS_PORT),
    }
    threads = {}
    for name, server in servers.items():
        thread = threading.Thread(target=server.run, daemon=True, name=f"test-{name}")
        thread.start()
        threads[name] = thread
    deadline = time.monotonic() + 30
    for server in servers.values():
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
    assert all(server.started for server in servers.values()), "сервисы не поднялись"

    yield {
        "orgs": ORGS_BASE,
        "equipment": EQUIPMENT_BASE,
        "telemetry": TELEMETRY_BASE,
        "reports": REPORTS_BASE,
    }

    for server in servers.values():
        server.should_exit = True
    for thread in threads.values():
        thread.join(timeout=10)


@pytest.fixture(scope="session")
def orgs(services) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=ORGS_BASE, timeout=30) as client:
        yield client


@pytest.fixture(scope="session")
def equipment(services) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=EQUIPMENT_BASE, timeout=30) as client:
        yield client


@pytest.fixture(scope="session")
def telemetry(services) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=TELEMETRY_BASE, timeout=60) as client:
        yield client


@pytest.fixture(scope="session")
def reports(services) -> Iterator[httpx.Client]:
    with httpx.Client(base_url=REPORTS_BASE, timeout=60) as client:
        yield client


# ---------- Хелперы (реальные HTTP-вызовы) ----------


def register_org(orgs: httpx.Client, org_name: str | None = None, tariff: str = "free") -> dict:
    suffix = uuid.uuid4().hex[:8]
    email = f"owner-{suffix}@example.com"
    response = orgs.post(
        "/api/v1/orgs/register",
        json={
            "org_name": org_name or f"Тестовая организация {suffix}",
            "email": email,
            "password": "Passw0rd123",
            "user_name": "Владелец Тестовый",
        },
    )
    assert response.status_code == 201, response.text
    data = response.json()
    data.update(email=email, password="Passw0rd123")
    if tariff != "free":
        with owner_psql() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE orgs.organizations SET tariff = %s WHERE id = %s",
                (tariff, data["org_id"]),
            )
            conn.commit()
    return data


def login(orgs: httpx.Client, email: str, password: str) -> dict:
    response = orgs.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def bearer(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def create_station(equipment: httpx.Client, tokens: dict, **overrides) -> dict:
    """Станция с параметрами temp/ph; возвращает ответ с device_key.

    Диапазоны — ФИЗИЧЕСКИЕ (§8/§22 п. 28): вне диапазона -> out_of_range/QC;
    нормативы живут в пороговых правилах (§9), не в min/max параметра.
    """
    suffix = uuid.uuid4().hex[:6]
    payload = {
        "code": f"st-{suffix}",
        "name": f"Станция {suffix}",
        "expected_interval_s": 60,
        "params": [
            {"code": "temp", "unit": "°C", "min_value": -5.0, "max_value": 40.0},
            {"code": "ph", "unit": "ед. pH", "min_value": 0.0, "max_value": 14.0},
        ],
    }
    payload.update(overrides)
    response = equipment.post("/api/v1/stations", json=payload, headers=bearer(tokens))
    assert response.status_code == 201, response.text
    return response.json()


def send_points(telemetry: httpx.Client, device_key: str, points: list[dict]) -> httpx.Response:
    return telemetry.post(
        "/internal/data",
        json={"points": points},
        headers={"X-Station-Token": device_key},
    )
