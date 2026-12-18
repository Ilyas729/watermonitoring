"""Бюджет соединений (A3): единый источник, таймауты, предел max_connections.

Ревизия 5 (A1): все подключения — только через URL из tests/conftest
(единый источник истины после load_env); литеральные пароли-заглушки
удалены — именно они приводили к «password authentication failed» на
кластерах, где .env сгенерирован init-env'ом со случайными паролями.
"""
from __future__ import annotations

import psycopg
import pytest

from common.connections import ENGINES, budget_limit, peak_connections, spec_for
from tests.conftest import (
    ORG_URL,
    PLATFORM_APP_URL,
    REPORTS_WORKER_DATABASE_URL,
    TELEMETRY_URL,
    url_as_psycopg,
)

pytestmark = pytest.mark.common


def test_1_budget_fits_max_connections() -> None:
    """Суммарный пик пулов ≤ max_connections − резерв суперпользователя."""
    assert peak_connections() <= budget_limit(), (
        f"бюджет {peak_connections()} превышает доступные {budget_limit()} соединений"
    )


def test_2_every_engine_has_spec() -> None:
    assert set(ENGINES) == {"orgs", "equipment", "telemetry", "reports", "reports_worker"}


def test_3_worker_timeout_longer_than_app() -> None:
    assert spec_for("reports_worker").statement_timeout_s == 60
    for name in ("orgs", "equipment", "telemetry", "reports"):
        assert spec_for(name).statement_timeout_s == 5, name


def test_4_engine_timeouts_live() -> None:
    """Таймауты применяются движками сервисов (options подключения, A2/A3)."""
    from sqlalchemy import text

    from common.database import make_engine
    from tests.conftest import EQUIPMENT_URL

    app_engine = make_engine(EQUIPMENT_URL, budget_name="equipment")
    with app_engine.connect() as conn:
        assert conn.execute(text("SHOW statement_timeout")).scalar_one() == "5s"
    app_engine.dispose()

    # Роль воркера — из conftest (REPORTS_WORKER_DATABASE_URL), без строковых
    # замен «reports-local -> reports-worker-local», ломавшихся на .env.
    worker_engine = make_engine(REPORTS_WORKER_DATABASE_URL, budget_name="reports_worker")
    with worker_engine.connect() as conn:
        assert conn.execute(text("SHOW statement_timeout")).scalar_one() in {"60s", "1min"}
    worker_engine.dispose()


def test_5_platform_app_has_no_schema_grants() -> None:
    """A2: platform_app не имеет грантов на схемы сервисов (платформенный слой)."""
    with psycopg.connect(url_as_psycopg(PLATFORM_APP_URL)) as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT has_schema_privilege('platform_app', s.nspname, 'USAGE')
            FROM pg_namespace s
            WHERE nspname IN ('orgs', 'auth', 'telemetry', 'equipment', 'reports')
            """
        )
        assert all(not row[0] for row in cur.fetchall())


def test_6_service_roles_isolated_to_own_schema() -> None:
    """Роль сервиса не имеет USAGE на чужие схемы (A2). Подключения — из
    conftest (ORG_URL/TELEMETRY_URL): пароль .env, база тестовая."""
    with psycopg.connect(url_as_psycopg(ORG_URL)) as conn, conn.cursor() as cur:
        cur.execute("SELECT has_schema_privilege('orgs_app', 'telemetry', 'USAGE')")
        assert cur.fetchone()[0] is False
        cur.execute("SELECT has_schema_privilege('orgs_app', 'equipment', 'USAGE')")
        assert cur.fetchone()[0] is False
    with psycopg.connect(url_as_psycopg(TELEMETRY_URL)) as conn, conn.cursor() as cur:
        cur.execute("SELECT has_schema_privilege('telemetry_app', 'equipment', 'USAGE')")
        assert cur.fetchone()[0] is False
    # orgs_app — единственный прикладной с полным доступом к auth (подпись JWT)
    assert "orgs_app" in ORG_URL
