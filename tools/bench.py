"""Бенчмарки этапа 3 (версия 2): замеры на реальном PostgreSQL 16.16.

    python manage.py bench --seed  # пересоздать platform_bench, залить 7,5 млн строк (30 сут)
    python manage.py bench --run   # прогнать замеры и записать docs/results/stage3_benchmark.*

Структура замеров (BASELINE §18, правки J-3/J-4/J-8):
    B1  пер-станционный цикл выборки (HTTP) с декомпозицией на время SQL и накладные вызова
    B2  накладные расходы RLS (with/without, отношение и проценты)
    B3  латентность выборки ряда за 24 ч (p50/p95) и деградация при росте таблицы +45 %
    B13a агрегационный замер (синтетика 7,5 млн строк за 30 сут)
    B13b нагрузочный прогон приёма (1000 станций, короткое окно, HTTP)
"""
from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import math
import os
import random
import statistics
import subprocess
import sys
import threading
import time
import uuid as uuid_mod
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

BENCH_DB = os.environ.get("PLATFORM_BENCH_DB", "platform_bench")
ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "docs" / "results"

PRO_INTERVAL_S = 34.56  # 75 000 точек на серию за 30 суток
DAYS = 30
PRO_STATIONS = 20
PARAMS = ["temp", "ph", "do", "turb", "ec"]
LOAD_STATIONS = 1000

BENCH_PASSWORD = "Bench1234"


def _urls() -> dict:
    admin = os.environ.get(
        "PYTEST_ADMIN_URL",
        os.environ.get("DATABASE_ADMIN_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/postgres"),
    )
    head = admin.split("@")[1].split("/")[0]
    pw = lambda var, d: os.environ.get(var, d)  # noqa: E731
    return {
        "admin": admin,
        "orgs": f"postgresql+psycopg://orgs_app:{pw('ORGS_APP_PASSWORD', 'orgs-local')}@{head}/{BENCH_DB}",
        "equipment": f"postgresql+psycopg://equipment_app:{pw('EQUIPMENT_APP_PASSWORD', 'equipment-local')}@{head}/{BENCH_DB}",
        "telemetry": f"postgresql+psycopg://telemetry_app:{pw('TELEMETRY_APP_PASSWORD', 'telemetry-local')}@{head}/{BENCH_DB}",
        "owner": f"postgresql+psycopg://platform_owner:{pw('PLATFORM_OWNER_PASSWORD', 'owner-local')}@{head}/{BENCH_DB}",
    }


def _psql(url: str):
    import psycopg

    return psycopg.connect(url.replace("postgresql+psycopg://", "postgresql://"))


# ============================================================ SEED


def _base_value(code: str, t_seconds: float, rng: random.Random) -> float:
    day_phase = 2 * math.pi * (t_seconds % 86400) / 86400
    base = {
        "temp": 12.0 + 5.0 * math.sin(day_phase - 1.1),
        "ph": 7.35 + 0.22 * math.sin(day_phase - 2.1),
        "do": 9.2 + 1.7 * math.sin(day_phase - 1.4),
        "turb": 8.0 + 3.5 * abs(math.sin(day_phase / 2)),
        "ec": 560.0 + 80.0 * math.sin(day_phase / 3),
    }[code]
    noise = {"temp": 0.12, "ph": 0.03, "do": 0.16, "turb": 0.9, "ec": 18.0}[code]
    return round(base + rng.gauss(0, noise), 3)


def _copy_series(owner_cur, org_id: str, station_id, params: list[dict], interval_s: float, days: int, seed: int) -> int:
    """COPY точек одной станции; возвращает число точек."""
    rng = random.Random(seed)
    now = datetime.now(UTC)
    start = (now - timedelta(days=days)).replace(minute=0, second=0, microsecond=0)
    steps = int(days * 86400 / interval_s)
    buf = io.StringIO()
    for param in params:
        buf.seek(0)
        buf.truncate()
        for i in range(steps):
            ts = start + timedelta(seconds=i * interval_s)
            buf.write(f"{org_id},{param['id']},{ts.isoformat()},{_base_value(param['code'], i * interval_s, rng)},g\n")
        with owner_cur.copy(
            "COPY telemetry.points (org_id, parameter_id, ts, value, quality) "
            "FROM STDIN WITH (FORMAT csv)"
        ) as copy:
            copy.write(buf.getvalue())
    return steps * len(params)


def seed_bench() -> None:
    from sqlalchemy import create_engine, text

    from tools.bootstrap import ensure_platform

    urls = _urls()
    ensure_platform(
        urls["admin"], BENCH_DB,
        os.environ.get("PLATFORM_OWNER_PASSWORD", "owner-local"),
        os.environ.get("PLATFORM_APP_PASSWORD", "app-local"),
        role_passwords={
            "orgs_app": os.environ.get("ORGS_APP_PASSWORD", "orgs-local"),
            "equipment_app": os.environ.get("EQUIPMENT_APP_PASSWORD", "equipment-local"),
            "telemetry_app": os.environ.get("TELEMETRY_APP_PASSWORD", "telemetry-local"),
            "reports_app": os.environ.get("REPORTS_APP_PASSWORD", "reports-local"),
            "reports_worker": os.environ.get("REPORTS_WORKER_PASSWORD", "reports-worker-local"),
        },
    )

    os.environ["MIGRATE_DATABASE_URL"] = urls["owner"]
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(cfg, "head")

    from services.orgs.security import hash_password, sha256_hex
    from services.orgs.tokens import generate_keypair

    # Ключ подписи — от platform_owner (полный доступ к auth.keys только у orgs_app
    # и владельца; бенчмарк не поднимает сервис orgs перед сидом).
    engine = create_engine(urls["owner"])
    with engine.begin() as conn:
        if conn.execute(text("SELECT count(*) FROM auth.keys WHERE active")).scalar_one() == 0:
            kid, private_pem, public_pem = generate_keypair()
            conn.execute(
                text("INSERT INTO auth.keys (kid, public_pem, private_pem, active) VALUES (:k, :p, :r, true)"),
                {"k": kid, "p": public_pem, "r": private_pem},
            )
    engine.dispose()

    print("Сидаю бенчмарк-данные (это занимает 1-3 минуты)…")
    t0 = time.perf_counter()
    # COPY от platform_owner: PostgreSQL не поддерживает COPY на таблицах с RLS.
    # Запись через API (/internal/data) выполняется под RLS — см. B13b.
    with (
        _psql(urls["orgs"]) as orgs_conn,
        _psql(urls["equipment"]) as eq_conn,
        _psql(urls["owner"]) as owner_conn,
    ):
        cur = orgs_conn.cursor()
        eqcur = eq_conn.cursor()
        owner_cur = owner_conn.cursor()
        # 1 Pro: 20 станций x 5 параметров x 30 сут x 34.56 c = 7 500 000 точек
        cur.execute("SELECT set_config('app.org_id', '', false)")
        row = cur.execute(
            "SELECT * FROM orgs.register_org(%s, %s, %s, %s, %s, 'pro')",
            ("Бенчмарк-Про", "bench-pro", "bench@example.com",
             hash_password(BENCH_PASSWORD), "Бенч Оператор"),
        ).fetchone()
        pro_org, _bench_user = str(row[0]), str(row[1])
        orgs_conn.commit()  # организация видна соединению equipment (FK) — ревизия 5
        cur.execute("SELECT set_config('app.org_id', %s, false)", (pro_org,))

        station_params: list[tuple[str, list[dict]]] = []
        tokens: list[str] = []
        for idx in range(PRO_STATIONS):
            token = "st_bench_" + uuid_mod.uuid4().hex
            eqcur.execute("SELECT set_config('app.org_id', %s, false)", (pro_org,))
            eqcur.execute(
                "INSERT INTO equipment.stations (org_id, code, name, expected_interval_s) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                (pro_org, f"bench-{idx:02d}", f"Бенчмарк станция {idx:02d}", 35),
            )
            station_id = eqcur.fetchone()[0]
            eqcur.execute(
                "INSERT INTO equipment.device_keys (org_id, station_id, key_prefix, key_hash) "
                "VALUES (%s, %s, %s, %s)",
                (pro_org, station_id, token[:10], sha256_hex(token)),
            )
            params = []
            for code in PARAMS:
                eqcur.execute(
                    "INSERT INTO equipment.parameters (org_id, station_id, code, unit, min_value, max_value) "
                    "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                    (pro_org, station_id, code, "ед.", None, None),
                )
                params.append({"id": eqcur.fetchone()[0], "code": code})
            station_params.append((station_id, params))
            tokens.append(token)
        orgs_conn.commit()
        eq_conn.commit()
        total = 0
        for i, (station_id, params) in enumerate(station_params):
            total += _copy_series(owner_cur, str(pro_org), station_id, params, PRO_INTERVAL_S, DAYS, seed=1000 + i)
            owner_conn.commit()
            print(f"  станция {i + 1}/{PRO_STATIONS} — всего {total:,} точек", end="\r")
        print()

        # 3 Free: по 2 станции x 2 параметра x 60 c x 30 сут
        for free_idx, slug in enumerate(("bench-free-1", "bench-free-2", "bench-free-3")):
            cur.execute("SELECT set_config('app.org_id', '', false)")
            row = cur.execute(
                "SELECT * FROM orgs.register_org(%s, %s, %s, %s, %s, 'free')",
                (f"Бенчмарк-Free-{free_idx + 1}", slug,
                 f"bench-free-{free_idx + 1}@example.com",
                 hash_password(BENCH_PASSWORD), "Free владелец"),
            ).fetchone()
            free_org = str(row[0])
            orgs_conn.commit()  # FK: организация закоммичена до станций — ревизия 5
            eqcur.execute("SELECT set_config('app.org_id', %s, false)", (free_org,))
            for st in range(2):
                eqcur.execute(
                    "INSERT INTO equipment.stations (org_id, code, name, expected_interval_s) "
                    "VALUES (%s, %s, %s, 60) RETURNING id",
                    (free_org, f"free-{free_idx}-{st}", f"Free станция {free_idx}-{st}"),
                )
                free_station = eqcur.fetchone()[0]
                fparams = []
                for code in ("temp", "ph"):
                    eqcur.execute(
                        "INSERT INTO equipment.parameters (org_id, station_id, code, unit) "
                        "VALUES (%s, %s, %s, 'ед.') RETURNING id",
                        (free_org, free_station, code),
                    )
                    fparams.append({"id": eqcur.fetchone()[0], "code": code})
                orgs_conn.commit()
                eq_conn.commit()
                total += _copy_series(owner_cur, str(free_org), free_station, fparams, 60, DAYS, seed=2000 + free_idx)
                owner_conn.commit()
        orgs_conn.commit()
        eq_conn.commit()
    print(f"Готово за {time.perf_counter() - t0:.0f} с. Всего точек: {total:,}")
    print(f"Вход: bench@example.com / {BENCH_PASSWORD}")

    tokens_path = ROOT / "var" / "bench-station-tokens.txt"
    tokens_path.parent.mkdir(parents=True, exist_ok=True)
    tokens_path.write_text(
        "\n".join(tokens), encoding="utf-8"
    )
    print(f"Токены первых станций: {tokens_path}")


# ============================================================ RUN


def _pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1))))
    return ordered[k]


def _pg_meta(conn) -> dict:
    version = conn.execute("SELECT version()").fetchone()[0]
    total_rows = conn.execute("SELECT count(*) FROM telemetry.points").fetchone()[0]
    size = conn.execute(
        "SELECT pg_size_pretty(pg_total_relation_size('telemetry.points'))"
    ).fetchone()[0]
    return {
        "pg_version": version.split(",")[0],
        "pg_full_version": version,
        "points_rows": total_rows,
        "points_table_size": size,
        "pinned_image": "postgres:16.16",
    }


def _login(base_auth: str, email: str, password: str) -> dict:
    import httpx

    response = httpx.post(f"{base_auth}/api/v1/auth/login", json={"email": email, "password": password}, timeout=15)
    response.raise_for_status()
    return response.json()


def run_bench() -> None:
    urls = _urls()
    # Окружение выставляется ДО импорта приложений: модульные объекты `app`
    # строятся при импорте и должны смотреть в бенчмарк-базу.
    internal_token = os.environ.get("BENCH_INTERNAL_TOKEN", "bench-internal")
    os.environ["ORGS_DATABASE_URL"] = urls["orgs"]
    os.environ["EQUIPMENT_DATABASE_URL"] = urls["equipment"]
    os.environ["TELEMETRY_DATABASE_URL"] = urls["telemetry"]
    os.environ["REPORTS_WORKER_ENABLED"] = "0"
    os.environ["TELEMETRY_RETENTION_ENABLED"] = "0"
    os.environ["EMAIL_TRANSPORT"] = "console"
    os.environ["PORTAL_BASE_URL"] = "http://localhost:5173"
    os.environ["EQUIPMENT_PORT"] = "8095"
    os.environ["TELEMETRY_PORT"] = "8096"
    os.environ["ORGS_PORT"] = "8097"
    os.environ["EQUIPMENT_INTERNAL_URL"] = "http://127.0.0.1:8095"
    os.environ["ORGS_INTERNAL_URL"] = "http://127.0.0.1:8097"
    os.environ["TELEMETRY_INTERNAL_URL"] = "http://127.0.0.1:8096"
    os.environ["INTERNAL_TOKEN"] = internal_token

    import httpx
    import uvicorn

    from services.equipment.app import build_app as build_equipment_app
    from services.orgs.app import build_app as build_orgs_app
    from services.orgs.security import hash_password
    from services.telemetry.app import build_app as build_telemetry_app

    csv_rows: list[str] = ["test,station,iteration,ms"]

    def record(test: str, station: str, iteration: int, ms: float) -> None:
        csv_rows.append(f"{test},{station},{iteration},{ms:.1f}")

    # ---------- реальные серверы для HTTP-замеров ----------
    equipment_server = uvicorn.Server(uvicorn.Config(build_equipment_app(), host="127.0.0.1", port=8095, log_level="warning"))
    telemetry_server = uvicorn.Server(uvicorn.Config(build_telemetry_app(), host="127.0.0.1", port=8096, log_level="warning"))
    orgs_server = uvicorn.Server(uvicorn.Config(build_orgs_app(), host="127.0.0.1", port=8097, log_level="warning"))
    for server in (equipment_server, telemetry_server, orgs_server):
        threading.Thread(target=server.run, daemon=True).start()
    for server in (equipment_server, telemetry_server, orgs_server):
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.1)
    base_telemetry = "http://127.0.0.1:8096"
    base_auth = "http://127.0.0.1:8097"  # логин живёт в orgs после слияния auth (A1)

    # Идемпотентность: сносим станцию роста и нагрузочную организацию прошлых прогонов
    with _psql(urls["owner"]) as cleanup, cleanup.cursor() as cur:
        cur.execute("DELETE FROM orgs.organizations WHERE slug = 'bench-load'")
        cur.execute("DELETE FROM equipment.stations WHERE code = 'bench-grow'")
        cleanup.commit()

    print("Замеры (это занимает несколько минут)…")
    meta: dict = {}
    # служебные выборки — от platform_owner (RLS скрывает данные без контекста)
    with _psql(urls["owner"]) as conn, conn.cursor() as cur:
        meta.update(_pg_meta(cur))
        cur.execute("SELECT s.id, s.code FROM equipment.stations s ORDER BY s.code LIMIT 20")
        pro_stations = [(str(r[0]), r[1]) for r in cur.fetchall()]
        cur.execute("SELECT id FROM orgs.organizations WHERE slug = 'bench-pro'")
        pro_org = str(cur.fetchone()[0])
        cur.execute("SELECT p.id, p.code FROM equipment.parameters p JOIN equipment.stations s ON s.id = p.station_id WHERE s.code = 'bench-00' ORDER BY p.code")
        params_bench00 = [(str(r[0]), r[1]) for r in cur.fetchall()]

    now = datetime.now(UTC)
    t_from = (now - timedelta(hours=24)).isoformat()
    t_to = now.isoformat()

    # ---------- B1: пер-станционный цикл (HTTP) + SQL-декомпозиция ----------
    tokens = _login(base_auth, "bench@example.com", BENCH_PASSWORD)
    auth_header = {"Authorization": f"Bearer {tokens['access_token']}"}

    b1_sql_ms: list[float] = []
    b1_cycle_ms: list[float] = []
    for station_id, code in pro_stations:
        t0 = time.perf_counter()
        response = httpx.get(
            f"{base_telemetry}/api/v1/telemetry/stations/{station_id}/series",
            params={"t_from": t_from, "t_to": t_to},
            headers=auth_header,
            timeout=60,
        )
        cycle = (time.perf_counter() - t0) * 1000
        assert response.status_code == 200, response.text
        b1_cycle_ms.append(cycle)
        record("b1_http_cycle", code, 0, cycle)

        # тот же запрос на уровне SQL (5 параметров: count + bucketed)
        t0 = time.perf_counter()
        with _psql(urls["telemetry"]) as c2, c2.cursor() as cur2:
            cur2.execute("SELECT set_config('app.org_id', %s, false)", (pro_org,))
            for pid, _ in params_bench00:
                cur2.execute(
                    "SELECT count(*) FROM telemetry.points WHERE parameter_id = %s AND ts >= %s AND ts < %s",
                    (pid, t_from, t_to),
                )
                cur2.execute(
                    "SELECT to_timestamp(floor(extract(epoch FROM ts)/60)*60) b, avg(value), min(value), max(value), count(*) "
                    "FROM telemetry.points WHERE parameter_id = %s AND ts >= %s AND ts < %s GROUP BY 1 ORDER BY 1",
                    (pid, t_from, t_to),
                )
        sql_ms = (time.perf_counter() - t0) * 1000
        b1_sql_ms.append(sql_ms)
        record("b1_sql_query", code, 0, sql_ms)

    sum_query = sum(b1_sql_ms)
    total_cycle = sum(b1_cycle_ms)
    overhead = total_cycle - sum_query
    b1 = {
        "description": "Пер-станционный цикл выборки (24 ч, 5 параметров, лимит 2000 точек/параметр)",
        "stations": len(pro_stations),
        "per_station_cycle_ms": [round(m, 1) for m in b1_cycle_ms],
        "per_station_query_ms": [round(m, 1) for m in b1_sql_ms],
        "total_cycle_ms": round(total_cycle, 1),
        "sum_query_ms": round(sum_query, 1),
        "overhead_ms": round(overhead, 1),
        "overhead_per_station_ms": round(overhead / len(pro_stations), 1),
        "note": "overhead = HTTP-цикл минус SQL: сериализация, HTTP, пул соединений",
    }
    print(f"B1: цикл {total_cycle:.0f} мс, SQL {sum_query:.0f} мс, накладные {overhead:.0f} мс")

    # ---------- B2: накладные расходы RLS ----------
    def _loop_rls() -> float:
        """Соединение открывается один раз, контекст RLS устанавливается один раз:
        в замер попадает только стоимость политик на каждый запрос."""
        with _psql(urls["telemetry"]) as c, c.cursor() as cur:
            cur.execute("SELECT set_config('app.org_id', %s, false)", (pro_org,))
            for _ in range(3):  # прогрев
                for pid, _ in params_bench00:
                    cur.execute(
                        "SELECT to_timestamp(floor(extract(epoch FROM ts)/60)*60) b, avg(value), min(value), max(value), count(*) FROM telemetry.points WHERE parameter_id = %s AND ts >= %s AND ts < %s GROUP BY 1 ORDER BY 1",
                        (pid, t_from, t_to),
                    )
                    cur.fetchall()
            t0 = time.perf_counter()
            for pid, _ in params_bench00:
                cur.execute(
                    "SELECT to_timestamp(floor(extract(epoch FROM ts)/60)*60) b, avg(value), min(value), max(value), count(*) FROM telemetry.points WHERE parameter_id = %s AND ts >= %s AND ts < %s GROUP BY 1 ORDER BY 1",
                    (pid, t_from, t_to),
                )
                cur.fetchall()
            return (time.perf_counter() - t0) * 1000

    def _loop_no_rls() -> float:
        with _psql(urls["owner"]) as c, c.cursor() as cur:
            for _ in range(3):
                for pid, _ in params_bench00:
                    cur.execute(
                        "SELECT to_timestamp(floor(extract(epoch FROM ts)/60)*60) b, avg(value), min(value), max(value), count(*) FROM telemetry.points WHERE parameter_id = %s AND ts >= %s AND ts < %s GROUP BY 1 ORDER BY 1",
                        (pid, t_from, t_to),
                    )
                    cur.fetchall()
            t0 = time.perf_counter()
            for pid, _ in params_bench00:
                cur.execute(
                    "SELECT to_timestamp(floor(extract(epoch FROM ts)/60)*60) b, avg(value), min(value), max(value), count(*) FROM telemetry.points WHERE parameter_id = %s AND ts >= %s AND ts < %s GROUP BY 1 ORDER BY 1",
                    (pid, t_from, t_to),
                )
                cur.fetchall()
            return (time.perf_counter() - t0) * 1000

    with_rls = [_loop_rls() for _ in range(20)]
    without_rls = [_loop_no_rls() for _ in range(20)]
    for i, m in enumerate(with_rls):
        record("b2_with_rls", "loop", i, m)
    for i, m in enumerate(without_rls):
        record("b2_without_rls", "loop", i, m)
    med_rls = statistics.median(with_rls)
    med_no = statistics.median(without_rls)
    b2 = {
        "description": "Накладные расходы RLS: бакетированная выборка ряда (реальная нагрузка) от telemetry_app (RLS) против platform_owner (без RLS); контекст устанавливается один раз на соединение, есть прогрев",
        "iterations": 20,
        "with_rls_ms_median": round(med_rls, 1),
        "without_rls_ms_median": round(med_no, 1),
        "overhead_ratio": round(med_rls / med_no, 4),
        "overhead_percent": round((med_rls / med_no - 1) * 100, 2),
        "per_station_ms_with_rls": round(med_rls / len(params_bench00), 1),
    }
    print(f"B2: RLS +{b2['overhead_percent']}%")

    # ---------- B3: латентность выборки + деградация при росте таблицы ----------
    def _latency_sample(station_id: str, pid: str) -> float:
        t0 = time.perf_counter()
        with _psql(urls["telemetry"]) as c, c.cursor() as cur:
            cur.execute("SELECT set_config('app.org_id', %s, false)", (pro_org,))
            cur.execute(
                "SELECT to_timestamp(floor(extract(epoch FROM ts)/60)*60) b, avg(value), min(value), max(value), count(*) "
                "FROM telemetry.points WHERE parameter_id = %s AND ts >= %s AND ts < %s GROUP BY 1 ORDER BY 1",
                (pid, t_from, t_to),
            )
            cur.fetchall()
        return (time.perf_counter() - t0) * 1000

    sample_pid = params_bench00[0][0]
    # Выравнивание планов: свежая статистика и прогрев перед каждым замером
    with _psql(urls["owner"]) as c, c.cursor() as cur:
        cur.execute("ANALYZE telemetry.points")
        c.commit()
    for _ in range(5):
        _latency_sample(pro_stations[0][0], sample_pid)
    b3_before = [_latency_sample(pro_stations[0][0], sample_pid) for _ in range(30)]
    for i, m in enumerate(b3_before):
        record("b3_query_before_growth", "bench-00", i, m)
    b3 = {
        "description": "Выборка ряда за 24 ч (бакеты 60 с) до и после роста таблицы на +45 %",
        "target_ms": 500,
        "before": {
            "points_rows": meta["points_rows"],
            "p50_ms": round(statistics.median(b3_before), 1),
            "p95_ms": round(_pct(b3_before, 95), 1),
        },
    }

    print("B3 (деградация): доливаю +45 % строк…")
    with _psql(urls["owner"]) as owner_conn:
        cur = owner_conn.cursor()  # COPY — от владельца (RLS-ограничение PostgreSQL)
        cur.execute(
            "INSERT INTO equipment.stations (org_id, code, name, expected_interval_s) "
            "VALUES (%s, 'bench-grow', 'Станция роста', 35) RETURNING id",
            (pro_org,),
        )
        grow_station = cur.fetchone()[0]
        gparams = []
        for code in PARAMS:
            cur.execute(
                "INSERT INTO equipment.parameters (org_id, station_id, code, unit) "
                "VALUES (%s, %s, %s, 'ед.') RETURNING id",
                (pro_org, grow_station, code),
            )
            gparams.append({"id": cur.fetchone()[0], "code": code})
        owner_conn.commit()
        added = 0
        target = int(meta["points_rows"] * 0.45) + 1
        # доливаем данные задним числом (окно вне 24 ч, чтобы не менять B1/B3-запрос)
        past = now - timedelta(days=60)
        for param in gparams:
            buf = io.StringIO()
            steps = target // len(gparams)
            rng = random.Random(77)
            for i in range(steps):
                ts = past + timedelta(seconds=i * (DAYS * 86400 / steps))
                buf.write(f"{pro_org},{param['id']},{ts.isoformat()},{_base_value(param['code'], i * 60, rng)},g\n")
            with cur.copy(
                "COPY telemetry.points (org_id, parameter_id, ts, value, quality) "
                "FROM STDIN WITH (FORMAT csv)"
            ) as copy:
                copy.write(buf.getvalue())
            added += steps
        owner_conn.commit()  # ревизия 5: было conn.commit() — закрытое
        # соединение блока meta -> "the connection is closed" (B3-рост)
        rows_after = cur.execute("SELECT count(*) FROM telemetry.points").fetchone()[0]

    with _psql(urls["owner"]) as c, c.cursor() as cur:
        cur.execute("ANALYZE telemetry.points")
        c.commit()
    time.sleep(2)
    for _ in range(5):
        _latency_sample(pro_stations[0][0], sample_pid)
    b3_after = [_latency_sample(pro_stations[0][0], sample_pid) for _ in range(30)]
    for i, m in enumerate(b3_after):
        record("b3_query_after_growth", "bench-00", i, m)
    p95_before = b3["before"]["p95_ms"]
    p95_after = round(_pct(b3_after, 95), 1)
    b3["after"] = {
        "points_rows": rows_after,
        "growth_percent": round((rows_after / meta["points_rows"] - 1) * 100, 1),
        "p50_ms": round(statistics.median(b3_after), 1),
        "p95_ms": p95_after,
    }
    b3["degradation_p95_percent"] = round((p95_after / p95_before - 1) * 100, 1)
    b3["verdict"] = "OK: p95 < 500 мс" if p95_after < 500 else "FAIL: p95 >= 500 мс"
    print(f"B3: p95 {p95_before} -> {p95_after} мс (+{b3['degradation_p95_percent']}%), рост таблицы {b3['after']['growth_percent']}%")

    # ---------- B13a: агрегационный замер (7,5 млн строк, 30 сут) ----------
    # Группировка по parameter_id: телеметрия не читает схему equipment —
    # соответствие parameter -> станцию даёт equipment через внутренний API.
    agg_sql = (
        "SELECT p.parameter_id, date_trunc('day', p.ts) AS day, avg(p.value), min(p.value), max(p.value), count(*) "
        "FROM telemetry.points p "
        "WHERE p.org_id = %s AND p.ts > now() - interval '30 days' "
        "GROUP BY 1, 2 ORDER BY 1, 2"
    )
    with _psql(urls["telemetry"]) as c, c.cursor() as cur:
        cur.execute("SELECT set_config('app.org_id', %s, false)", (pro_org,))
        t0 = time.perf_counter()
        cur.execute(agg_sql, (pro_org,))
        rows = cur.fetchall()
        agg_ms = (time.perf_counter() - t0) * 1000
        cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + agg_sql, (pro_org,))
        agg_plan = "\n".join(r[0] for r in cur.fetchall())
    record("b13a_aggregation", "pro-org", 0, agg_ms)
    b13a = {
        "description": "Агрегационный замер: синтетика Pro-организации, 30 суток, суточные бакеты по всем параметрам (parameter_id; маппинг на станции — equipment)",
        "rows_in_window": 7_500_000,
        "result_rows": len(rows),
        "duration_ms": round(agg_ms, 1),
        "explain_analyze": agg_plan[:4000],
    }
    print(f"B13a: агрегация {agg_ms:.0f} мс, строк результата {len(rows)}")

    # ---------- B13b: нагрузочный прогон приёма (1000 станций) ----------
    print("B13b: создаю 1000 станций для нагрузочного прогона…")
    with (
        _psql(urls["orgs"]) as orgs_conn,
        _psql(urls["equipment"]) as eq_conn,
        _psql(urls["owner"]) as owner_conn,
    ):
        cur = orgs_conn.cursor()
        eqcur = eq_conn.cursor()
        owncur = owner_conn.cursor()
        cur.execute("SELECT set_config('app.org_id', '', false)")
        # План pro: суточная квота сообщений 200 000 — прогон 60 000 точек
        # укладывается без поднятия квот (BASELINE §13).
        row = cur.execute(
            "SELECT * FROM orgs.register_org(%s, %s, %s, %s, %s, 'pro')",
            ("Бенчмарк-Нагрузка", "bench-load", f"bench-load-{uuid_mod.uuid4().hex[:8]}@example.com",
             hash_password(BENCH_PASSWORD), "Нагрузочный владелец"),
        ).fetchone()
        load_org = str(row[0])
        orgs_conn.commit()  # FK: организация закоммичена до станций — ревизия 5
        eqcur.execute("SELECT set_config('app.org_id', %s, false)", (load_org,))
        load_tokens: list[str] = []
        load_station_ids: list[str] = []
        for i in range(LOAD_STATIONS):
            token = "st_load_" + uuid_mod.uuid4().hex
            eqcur.execute(
                "INSERT INTO equipment.stations (org_id, code, name, expected_interval_s) "
                "VALUES (%s, %s, %s, 60) RETURNING id",
                (load_org, f"load-{i:04d}", f"Нагрузочная {i:04d}"),
            )
            station_id = eqcur.fetchone()[0]
            eqcur.execute(
                "INSERT INTO equipment.device_keys (org_id, station_id, key_prefix, key_hash) "
                "VALUES (%s, %s, %s, %s)",
                (load_org, station_id, token[:10], sha256_hex_safe(token)),
            )
            for code in ("temp", "ph", "do"):
                eqcur.execute(
                    "INSERT INTO equipment.parameters (org_id, station_id, code, unit) "
                    "VALUES (%s, %s, %s, 'ед.')",
                    (load_org, station_id, code),
                )
            load_tokens.append(token)
            load_station_ids.append(str(station_id))
        orgs_conn.commit()
        eq_conn.commit()
        # Ревизия 5 (свежий протокол, §22 п. 33): нагрузочные станции получают
        # ПОРОГОВЫЕ ПРАВИЛА — доменное ядро оценивает их в той же транзакции
        # приёма; без правил замер не отражал бы текущий код. Владелец БД —
        # RLS не применяется (INSERT напрямую).
        for sid in load_station_ids:
            owncur.execute(
                "INSERT INTO telemetry.threshold_rules "
                "(org_id, station_id, param_code, op, value_low, value_high, "
                " duration_sec, hysteresis_pct, close_delay_sec, enabled) VALUES "
                "(%(org)s, %(sid)s, 'temp', 'lte', NULL, 40.0, 180, 5.0, 120, true), "
                "(%(org)s, %(sid)s, 'ph', 'between', 6.0, 9.0, 180, 5.0, 120, true), "
                "(%(org)s, %(sid)s, 'do', 'gte', 6.0, NULL, 180, 5.0, 120, true)",
                {"org": load_org, "sid": sid},
            )
        owner_conn.commit()

    def _send_batch(token: str) -> tuple[float, int]:
        payload = {
            "points": [
                {"ts": (now - timedelta(seconds=600 - i * 10)).isoformat(), "values": {"temp": 10.5, "ph": 7.2, "do": 9.1}}
                for i in range(20)
            ]
        }
        t0 = time.perf_counter()
        response = httpx.post(
            f"{base_telemetry}/internal/data", json=payload,
            headers={"X-Station-Token": token}, timeout=60,
        )
        ms = (time.perf_counter() - t0) * 1000
        return ms, response.status_code

    intake_latencies: list[float] = []
    errors = 0
    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for ms, status in pool.map(_send_batch, load_tokens):
            if status != 200:
                errors += 1
            intake_latencies.append(ms)
    intake_wall = time.perf_counter() - t0
    points_sent = LOAD_STATIONS * 60
    for i, m in enumerate(intake_latencies):
        record("b13b_intake_request", "load", i, m)
    b13b = {
        "description": "Нагрузочный прогон приёма: 1000 станций, короткое окно (10 мин), 60 точек на запрос; на каждой станции 3 пороговых правила — доменное ядро оценивает их в транзакции приёма (ревизия 5, свежий протокол)",
        "stations": LOAD_STATIONS,
        "rules_per_station": 3,
        "points_sent": points_sent,
        "concurrency": 8,
        "wall_seconds": round(intake_wall, 2),
        "throughput_points_per_s": round(points_sent / intake_wall, 1),
        "latency_avg_ms": round(statistics.mean(intake_latencies), 1),
        "latency_p50_ms": round(statistics.median(intake_latencies), 1),
        "latency_p95_ms": round(_pct(intake_latencies, 95), 1),
        "latency_p99_ms": round(_pct(intake_latencies, 99), 1),
        "errors": errors,
    }
    print(f"B13b: {points_sent} точек за {intake_wall:.1f} с ({b13b['throughput_points_per_s']} т/с), ошибок {errors}")

    # ---------- B14: план free — приём до квотной стены (429) ----------
    print("B14: план free — приём до квотной стены…")
    with (
        _psql(urls["orgs"]) as orgs_conn,
        _psql(urls["equipment"]) as eq_conn,
    ):
        cur = orgs_conn.cursor()
        eqcur = eq_conn.cursor()
        cur.execute("SELECT set_config('app.org_id', '', false)")
        row = cur.execute(
            "SELECT * FROM orgs.register_org(%s, %s, %s, %s, %s, 'free')",
            ("Бенчмарк-Free", f"bench-free-wall-{uuid_mod.uuid4().hex[:6]}",
             f"bench-wall-{uuid_mod.uuid4().hex[:6]}@example.com",
             hash_password(BENCH_PASSWORD), "Free стена владелец"),
        ).fetchone()
        free_wall_org = str(row[0])
        orgs_conn.commit()  # FK: организация закоммичена до станции — ревизия 5
        eqcur.execute("SELECT set_config('app.org_id', %s, false)", (free_wall_org,))
        wall_token = "st_wall_" + uuid_mod.uuid4().hex
        eqcur.execute(
            "INSERT INTO equipment.stations (org_id, code, name, expected_interval_s) "
            "VALUES (%s, 'wall-0', 'Станция стены', 60) RETURNING id",
            (free_wall_org,),
        )
        wall_station = eqcur.fetchone()[0]
        eqcur.execute(
            "INSERT INTO equipment.device_keys (org_id, station_id, key_prefix, key_hash) "
            "VALUES (%s, %s, %s, %s)",
            (free_wall_org, wall_station, wall_token[:10], sha256_hex_safe(wall_token)),
        )
        for code in ("temp", "ph", "do"):
            eqcur.execute(
                "INSERT INTO equipment.parameters (org_id, station_id, code, unit) "
                "VALUES (%s, %s, %s, 'ед.')",
                (free_wall_org, wall_station, code),
            )
        orgs_conn.commit()
        eq_conn.commit()

    def _wall_batch(ts_index: int) -> dict:
        # Уникальные метки в прошлом (час назад и глубже): каждый батч —
        # НОВЫЕ точки, квота free считается по new_points (§6); повторные
        # метки сделали бы батчи дубликатами и стена не наступила бы.
        payload = {
            "points": [
                {"ts": (now - timedelta(seconds=3600 + (ts_index * 60 + j) * 2)).isoformat(),
                 "values": {"temp": 10.5, "ph": 7.2, "do": 9.1}}
                for j in range(60)
            ]
        }
        response = httpx.post(
            f"{base_telemetry}/internal/data", json=payload,
            headers={"X-Station-Token": wall_token}, timeout=60,
        )
        return {"status": response.status_code,
                "retry_after": response.headers.get("Retry-After")}

    wall_accepted = 0
    wall_batches = 0
    first_429: dict | None = None
    t0 = time.perf_counter()
    index = 0
    while wall_accepted < 10_000 and wall_batches < 400:
        outcome = _wall_batch(index)
        wall_batches += 1
        index += 1
        if outcome["status"] == 200:
            wall_accepted += 180  # 60 точек x 3 параметра
        elif outcome["status"] == 429:
            first_429 = outcome
            break
    wall_seconds = time.perf_counter() - t0
    for i in range(wall_batches):
        record("b14_free_batch", "wall", i, wall_seconds * 1000 / max(1, wall_batches))
    b14 = {
        "description": "План free против pro (§6): приём одной станции до суточной квоты сообщений — стена 429 с Retry-After; pro (B13b) квоту не встречает",
        "plan": "free",
        "messages_limit": 10_000,
        "batches_sent": wall_batches,
        "points_accepted": wall_accepted,
        "wall_seconds": round(wall_seconds, 2),
        "throughput_until_wall_points_per_s": round(wall_accepted / wall_seconds, 1) if wall_seconds else 0,
        "first_429": first_429,
        "stopped_reason": "429 quota_messages" if first_429 else "budget batches",
    }
    print(
        f"B14: free принял {wall_accepted} точек за {wall_batches} батчей "
        f"({wall_seconds:.1f} с), стена: {b14['stopped_reason']}"
    )

    # ---------- EXPLAIN-планы ----------
    with _psql(urls["telemetry"]) as c, c.cursor() as cur:
        cur.execute("SELECT set_config('app.org_id', %s, false)", (pro_org,))
        cur.execute(
            "EXPLAIN (ANALYZE, BUFFERS) SELECT count(*) FROM telemetry.points "
            "WHERE parameter_id = %s AND ts >= %s AND ts < %s",
            (sample_pid, t_from, t_to),
        )
        series_plan = "\n".join(r[0] for r in cur.fetchall())
        cur.execute(
            "EXPLAIN (ANALYZE, BUFFERS) " + agg_sql, (pro_org,)
        )
        agg_plan2 = "\n".join(r[0] for r in cur.fetchall())
        gaps_sql = (
            "SELECT ts, lag(ts) OVER (ORDER BY ts) AS prev FROM telemetry.points "
            "WHERE parameter_id = %s AND ts >= %s AND ts < %s"
        )
        cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + gaps_sql, (sample_pid, t_from, t_to))
        gaps_plan = "\n".join(r[0] for r in cur.fetchall())
        cur.execute(
            "EXPLAIN (ANALYZE, BUFFERS) INSERT INTO telemetry.points (org_id, parameter_id, ts, value, quality) "
            "VALUES (%s, %s, now(), 10.5, 'g') "
            "ON CONFLICT (parameter_id, ts) DO UPDATE SET value = EXCLUDED.value",
            (pro_org, sample_pid),
        )
        upsert_plan = "\n".join(r[0] for r in cur.fetchall())
        c.commit()

    # ---------- итоговый JSON v2 ----------
    meta["host"] = {
        "cpu": os.environ.get("BENCH_CPU", subprocess.run(["nproc"], capture_output=True, text=True).stdout.strip() + " vCPU"),
        "generated_at": datetime.now(UTC).isoformat(),
    }
    result = {
        "schema": "stage3-benchmark/2",
        "meta": meta,
        "b1_per_station_cycle": b1,
        "b2_rls_overhead": b2,
        "b3_series_latency_and_degradation": b3,
        "b13a_aggregation": b13a,
        "b13b_intake_load": b13b,
        "b14_free_quota_wall": b14,
        "explain_plans": {
            "series_24h_count": series_plan,
            "daily_aggregation": agg_plan or agg_plan2,
            "gaps_window": gaps_plan,
            "intake_upsert": upsert_plan,
        },
        "notes": [
            "Лимит точек: 2000 НА ПАРАМЕТР (J-4); при превышении — серверная агрегация в бакеты.",
            "Накладные расходы RLS считаются как отношение медиан with/without (J-3).",
            "B13a и B13b — независимые утверждения: агрегация по большим данным и приём при высокой частоте станций (J-8).",
            "Полнота 1.000 при нулевом ожидании помечается вырожденным случаем (BASELINE §16).",
            "Ревизия 5 (свежий протокол): нагрузочные станции B13b несут 3 пороговых правила — оценка правил в транзакции приёма входит в замер; B14 — план free до квотной стены 429 (free против pro, §6).",
        ],
    }

    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "stage3_benchmark.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (RESULTS / "stage3_benchmark.csv").write_text("\n".join(csv_rows) + "\n", encoding="utf-8")
    print(f"Записано: {RESULTS / 'stage3_benchmark.json'}")
    print(f"Записано: {RESULTS / 'stage3_benchmark.csv'}")


def sha256_hex_safe(value: str) -> str:
    import hashlib

    return hashlib.sha256(value.encode()).hexdigest()


def main(args: argparse.Namespace) -> None:
    if args.seed:
        seed_bench()
    elif args.run:
        run_bench()
    else:
        raise SystemExit("Укажите --seed и/или --run (можно последовательно)")
