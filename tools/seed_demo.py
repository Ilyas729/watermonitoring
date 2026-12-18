"""Демо-сид: 1 организация Pro + 3 Free, станции, телеметрия за 7 дней, пропуски.

Запуск: python manage.py seed (после migrate). Организации и станции пишутся
ролями своих сервисов (orgs_app / equipment_app) в контексте RLS — сид не
обходит изоляцию арендаторов; массовая загрузка точек идёт от platform_owner
(COPY не работает на таблицах с RLS — ограничение PostgreSQL).

B1: e-mail подтверждён у обоих демо-пользователей (нативный запуск без SMTP
не блокируется подтверждением). B3: платформенный оператор НЕ состоит ни в
одной организации — доступ только через панель и platform_audit.

Ревизия 3 (§8/§9, журнал §22 п. 28): физические диапазоны датчиков —
физические (pH 0–14 и т.п.), нормативы — отдельно в пороговых правилах
(питьевой профиль 'drinking' из миграции 0006). Правила создаются сидом
напрямую (rules_applied=true), события-эпизоды считаются ТЕМ ЖЕ движком
rules_engine, что и при приёме: демо-события консистентны точкам.
Демонстрационные сценарии: yauza-1 — дрейф pH выше 9 (закрытый эпизод),
moskva-2 — дефицит O₂ < 6 мг/дм³ в последние часы (открытый эпизод на
дашборде), oka-7 — 3 выброса мутности за физический диапазон (QC,
quality='s', без события).
"""
from __future__ import annotations

import io
import math
import os
import random
import secrets
from datetime import UTC, datetime, timedelta

import psycopg
from psycopg.types.json import Jsonb
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from services.orgs.security import hash_password, sha256_hex
from services.telemetry import rules_service

# Физические диапазоны ДАТЧИКОВ (§8: вне диапазона -> out_of_range/QC);
# нормативы живут в правилах (RULES_BY_CODE) и профиле 'drinking' (§9).
PRO_PARAMS = [
    ("temp", "°C", -5.0, 40.0),
    ("ph", "ед. pH", 0.0, 14.0),
    ("do", "мг/л", 0.0, 20.0),
    ("turb", "NTU", 0.0, 1000.0),
    ("ec", "мкСм/см", 0.0, 20000.0),
]
FREE_PARAMS = [("temp", "°C", -5.0, 40.0), ("ph", "ед. pH", 0.0, 14.0)]

# Пороговые правила из питьевого профиля (миграция 0006; pH/мутность —
# СанПиН 1.2.3685-21, O₂/EC — экспертные, «не норматив»).
RULES_BY_CODE = {
    "ph": {"op": "between", "value_low": 6.0, "value_high": 9.0},
    "turb": {"op": "lte", "value_high": 2.6},
    "do": {"op": "gte", "value_low": 6.0},
    "ec": {"op": "between", "value_low": 200.0, "value_high": 1000.0},
}
RULE_DEFAULTS = {"duration_sec": 180, "hysteresis_pct": 5.0, "close_delay_sec": 120}

PRO_STATIONS = ["yauza-1", "moskva-2", "oka-7", "klyazma-2", "skhodnya-5", "setun-3"]
PRO_NAMES = {
    "yauza-1": "Пост «Яуза-1» (р. Яуза, верховье)",
    "moskva-2": "Пост «Москва-2» (Москворецкая наб.)",
    "oka-7": "Пост «Ока-7» (р. Ока, Коломна)",
    "klyazma-2": "Пост «Клязьма-2» (р. Клязьма, Щёлково)",
    "skhodnya-5": "Пост «Сходня-5» (р. Сходня, Тушино)",
    "setun-3": "Пост «Сетунь-3» (р. Сетунь, Кунцево)",
}

FREE_ORGS = [
    ("ip-volkova", "ИП Волкова «ЭкоКонтроль»", "volkova@gidro.ru"),
    ("ano-chisty-bereg", "АНО «Чистый Берег»", "bereg@gidro.ru"),
    ("mup-vodokanal-test", "МУП «Водоканал-Тест»", "vodokanal@gidro.ru"),
]
FREE_STATION_SETS = [
    [("volkova-1", "Пост «Волкова-1» (пруд Северный)"), ("volkova-2", "Пост «Волкова-2» (р. Пехорка)")],
    [("bereg-1", "Пост «Берег-1» (оз. Святое)"), ("bereg-2", "Пост «Берег-2» (р. Нерская)")],
    [("vodokanal-1", "Пост «ВК-1» (водозабор)"), ("vodokanal-2", "Пост «ВК-2» (резервуар)")],
]

DAYS = 7
PASSWORD = "Demo1234"


def _value(code: str, t_seconds: float, rng: random.Random) -> float:
    """Правдоподобный суточный ход параметра + шум.

    Мутность — внутри норматива 2,6 ЕМФ (выбросы за физический диапазон
    вносятся отдельно как QC-глитчи, oka-7)."""
    day_phase = 2 * math.pi * (t_seconds % 86400) / 86400
    base = {
        "temp": 11.0 + 4.5 * math.sin(day_phase - 1.2),
        "ph": 7.4 + 0.25 * math.sin(day_phase - 2.0),
        "do": 9.0 + 1.8 * math.sin(day_phase - 1.5),
        "turb": 1.6 + 0.5 * abs(math.sin(day_phase / 2)),
        "ec": 540.0 + 90.0 * math.sin(day_phase / 3),
    }[code]
    noise = {"temp": 0.15, "ph": 0.04, "do": 0.2, "turb": 0.12, "ec": 25.0}[code]
    return round(base + rng.gauss(0, noise), 3)


def _connect(url_var: str, default: str) -> psycopg.Connection:
    url = (os.environ.get(url_var) or default).replace("postgresql+psycopg://", "postgresql://")
    return psycopg.connect(url)


def main() -> None:
    def _url(var: str, role: str, password: str) -> str:
        default = f"postgresql+psycopg://{role}:{password}@localhost:5432/platform"
        return os.environ.get(var, default).replace("postgresql+psycopg://", "postgresql://")

    owner_url = os.environ["MIGRATE_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://")
    orgs_url = _url("ORGS_DATABASE_URL", "orgs_app", "orgs-local")
    equipment_url = _url("EQUIPMENT_DATABASE_URL", "equipment_app", "equipment-local")

    with psycopg.connect(owner_url) as probe:
        with probe.cursor() as pcur:
            pcur.execute("SELECT 1 FROM orgs.organizations WHERE slug = 'gidroset-demo'")
            if pcur.fetchone():
                print("Демо-данные уже загружены (slug gidroset-demo).")
                _fix_operator_membership(probe)
                probe.commit()
                print("Проверка сида выполнена (членство оператора платформы отсутствует).")
                return

    with (
        _connect("ORGS_DATABASE_URL", orgs_url) as orgs_conn,
        _connect("EQUIPMENT_DATABASE_URL", equipment_url) as equipment_conn,
        psycopg.connect(owner_url) as owner_conn,
    ):
        print("Создаю организации и пользователей (через SECURITY DEFINER)…")
        tokens: list[tuple[str, str, str]] = []  # (org, station, device key)

        def _register(cur, org_name: str, slug: str, email: str, user_name: str, tariff: str):
            cur.execute("SELECT set_config('app.org_id', '', false)")
            row = cur.execute(
                "SELECT * FROM orgs.register_org(%s, %s, %s, %s, %s, %s)",
                (org_name, slug, email, hash_password(PASSWORD), user_name, tariff),
            ).fetchone()
            return str(row[0]), str(row[1])  # v_org_id, v_user_id

        with orgs_conn.cursor() as cur:
            # --- Pro-организация ---
            pro_org, demo_user = _register(
                cur, "ООО «ГидроСеть-Демо»", "gidroset-demo",
                "demo@gidro.ru", "Иван Петров", "pro",
            )
            # B1: e-mail подтверждён сразу — нативный запуск без Mailpit.
            cur.execute(
                "UPDATE orgs.users SET email_verified_at = now() WHERE id = %s",
                (demo_user,),
            )
            # B3: оператор платформы БЕЗ членства в организациях — только панель.
            cur.execute(
                "INSERT INTO orgs.users (email, password_hash, name, is_operator, email_verified_at) "
                "VALUES (%s, %s, %s, true, now()) RETURNING id",
                ("operator@gidro.ru", hash_password(PASSWORD), "Оператор Платформы"),
            )
            cur.execute(
                "INSERT INTO orgs.platform_audit (user_id, action, entity, payload) "
                "VALUES (NULL, 'seed.demo', 'platform', %s)",
                (Jsonb({"source": "seed_demo"}),),
            )
            cur.execute("SELECT set_config('app.org_id', %s, false)", (pro_org,))
            cur.execute(
                "INSERT INTO orgs.audit_log (org_id, user_id, action, entity, entity_id, payload) "
                "VALUES (%s, %s, 'seed.demo', 'organization', %s, %s)",
                (pro_org, demo_user, pro_org, Jsonb({"source": "seed_demo"})),
            )
            orgs_conn.commit()

        # --- станции и ключи устройств (equipment_app, RLS) ---
        pro_station_rows = []
        with equipment_conn.cursor() as ecur:
            def _create_station(org_id: str, code: str, name: str, interval_s: int, params_spec):
                ecur.execute("SELECT set_config('app.org_id', %s, false)", (org_id,))
                key = "st_" + secrets.token_urlsafe(32)
                ecur.execute(
                    """
                    INSERT INTO equipment.stations
                        (org_id, code, name, expected_interval_s,
                         normative_profile, rules_applied)
                    VALUES (%s, %s, %s, %s, 'drinking', true) RETURNING id
                    """,
                    (org_id, code, name, interval_s),
                )
                station_id = ecur.fetchone()[0]
                ecur.execute(
                    """
                    INSERT INTO equipment.device_keys (org_id, station_id, key_prefix, key_hash)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (org_id, station_id, key[:10], sha256_hex(key)),
                )
                params = []
                for pcode, unit, lo, hi in params_spec:
                    ecur.execute(
                        """
                        INSERT INTO equipment.parameters (org_id, station_id, code, unit, min_value, max_value)
                        VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
                        """,
                        (org_id, station_id, pcode, unit, lo, hi),
                    )
                    params.append({"id": ecur.fetchone()[0], "code": pcode, "lo": lo, "hi": hi})
                return {"id": station_id, "code": code, "params": params, "interval_s": interval_s}, key

            for code_name in PRO_STATIONS:
                station, key = _create_station(pro_org, code_name, PRO_NAMES[code_name], 60, PRO_PARAMS)
                pro_station_rows.append(station)
                tokens.append(("ООО «ГидроСеть-Демо»", PRO_NAMES[code_name], key))
            equipment_conn.commit()

            # --- 3 Free-организации ---
            free_station_rows = []
            for (slug, org_name, email), stations in zip(FREE_ORGS, FREE_STATION_SETS, strict=True):
                with orgs_conn.cursor() as ocur:
                    org_id, _ = _register(
                        ocur, org_name, slug, email, "Владелец демо-организации", "free"
                    )
                    ocur.execute(
                        "UPDATE orgs.users SET email_verified_at = now() "
                        "WHERE id = (SELECT user_id FROM orgs.memberships WHERE org_id = %s LIMIT 1)",
                        (org_id,),
                    )
                    orgs_conn.commit()
                for st_code, st_name in stations:
                    station, key = _create_station(org_id, st_code, st_name, 300, FREE_PARAMS)
                    free_station_rows.append((org_id, station))
                    tokens.append((org_name, st_name, key))
                equipment_conn.commit()

        # --- телеметрия (COPY от platform_owner: RLS не даёт COPY) ---
        print("Генерирую телеметрию Pro (6 станций, 5 параметров, 7 дней, 60 c)…")
        engine_owner = create_engine(os.environ["MIGRATE_DATABASE_URL"], pool_pre_ping=True)
        total_open_events = 0
        with Session(engine_owner) as rules_session:
            for station in pro_station_rows:
                overrides = DEMO_OVERRIDES.get(station["code"], {})
                total_open_events += _seed_station(
                    owner_conn, rules_session, pro_org, station, overrides
                )
            for org_id, station in free_station_rows:
                total_open_events += _seed_station(
                    owner_conn, rules_session, org_id, station, {}
                )

        # --- пропуски в двух станциях (демо отчёта по пропускам) ---
        print("Вношу демонстрационные пропуски…")
        with owner_conn.cursor() as ocur:
            gaps_plan = [
                (pro_station_rows[0]["params"][2]["id"], 1, 90),   # do, 90 мин
                (pro_station_rows[0]["params"][3]["id"], 2, 45),    # turb, 45 мин
                (pro_station_rows[3]["params"][0]["id"], 3, 150),  # temp, 150 мин
            ]
            now = datetime.now(UTC)
            for pid, day_ago, minutes in gaps_plan:
                window_start = now - timedelta(days=day_ago) - timedelta(hours=12)
                window_end = window_start + timedelta(minutes=minutes)
                ocur.execute(
                    "DELETE FROM telemetry.points WHERE parameter_id = %s AND ts BETWEEN %s AND %s",
                    (pid, window_start, window_end),
                )

            # --- журнал приёма (для панели оператора и квот) ---
            ocur.execute(
                """
                INSERT INTO telemetry.intake_batches
                (org_id, station_id, points, upserted, rejected, new_points, duration_ms)
                SELECT p.org_id, pr.station_id, count(*), count(*), 0, count(*), 15
                FROM telemetry.points p
                JOIN equipment.parameters pr ON pr.id = p.parameter_id
                GROUP BY p.org_id, pr.station_id
                """
            )
        owner_conn.commit()
        engine_owner.dispose()

    total = 6 * 5 * 7 * 1440 + 3 * 2 * 2 * 7 * 288
    print(f"Готово. Организаций: 1 Pro + 3 Free; станций: 12; точек ~{total:,}")
    print("Пороговые правила: питьевой профиль (pH 6–9, мутность ≤ 2,6, O₂ ≥ 6,0, EC 200–1000)")
    print(f"Открытых событий: {total_open_events} (дефицит O₂ на «Москва-2»)")
    print(f"Демо-вход: demo@gidro.ru / {PASSWORD}")
    print(f"Оператор:  operator@gidro.ru / {PASSWORD} (панель /operator, без членства в организациях)")
    token_file = _write_tokens(tokens)
    print(f"Ключи устройств сохранены: {token_file}")


# Демонстрационные сценарии ревизии 3 (§8/§9): окна [сек от начала ряда, сек]
DEMO_OVERRIDES = {
    # Дрейф pH выше 9 на «Яуза-1»: день 2, 10:00–11:30 — эпизод откроется
    # (duration 180 с) и закроется возвратом к норме через close_delay.
    "yauza-1": {
        "ph": [((1 * 86400) + 10 * 3600, (1 * 86400) + 11 * 3600 + 1800, 9.35)],
    },
    # Дефицит O₂ на «Москва-2»: последние 3 часа ряда — событие остаётся
    # открытым (демо четвёртого компонента дашборда, §5).
    "moskva-2": {
        "do": [(DAYS * 86400 - 3 * 3600, DAYS * 86400, 5.2)],
    },
    # Выбросы мутности за ФИЗИЧЕСКИЙ диапазон на «Ока-7» (3 точки):
    # quality='s', QC-счётчик; события нет (§8: out_of_range вне порогов).
    "oka-7": {
        "turb": [((2 * 86400) + 6 * 3600, (2 * 86400) + 6 * 3600 + 180, 1200.0)],
    },
}


def _seed_station(
    owner_conn: psycopg.Connection,
    rules_session: Session,
    org_id: str,
    station: dict,
    overrides: dict,
) -> int:
    """Точки станции (COPY) + правила из профиля + события движком rules_engine.

    Возвращает число ОТКРЫТЫХ событий станции. Правила и события пишет
    platform_owner (владелец обходит RLS; приём в бою пишет те же строки
    под telemetry_app в транзакции приёма — движок общий)."""
    interval_s = station["interval_s"]
    rng = random.Random(hash(station["id"]) & 0xFFFFFFFF)
    now = datetime.now(UTC)
    start = (now - timedelta(days=DAYS)).replace(minute=0, second=0, microsecond=0)
    steps = int(DAYS * 86400 / interval_s)

    # 1. Правила станции — из питьевого профиля, по фактическим параметрам.
    for param in station["params"]:
        rule = RULES_BY_CODE.get(param["code"])
        if not rule:
            continue
        rules_session.execute(
            text(
                """
                INSERT INTO telemetry.threshold_rules
                    (org_id, station_id, param_code, op, value_low, value_high,
                     duration_sec, hysteresis_pct, close_delay_sec, enabled)
                VALUES (:org, :sid, :code, :op, :low, :high, :dur, :hyst, :cd, true)
                ON CONFLICT (station_id, param_code) DO NOTHING
                """
            ),
            {
                "org": org_id, "sid": str(station["id"]), "code": param["code"],
                "op": rule["op"], "low": rule.get("value_low"),
                "high": rule.get("value_high"),
                "dur": RULE_DEFAULTS["duration_sec"],
                "hyst": RULE_DEFAULTS["hysteresis_pct"],
                "cd": RULE_DEFAULTS["close_delay_sec"],
            },
        )
    rules_session.commit()

    # 2. Точки: генерация с окнами-оверрайдами, COPY + движок эпизодов.
    unit_by_code = dict(
        rules_session.execute(
            text(
                "SELECT code, unit FROM equipment.parameters WHERE station_id = :sid"
            ),
            {"sid": str(station["id"])},
        ).all()
    )

    cur = owner_conn.cursor()
    opened_rows: list[dict] = []
    for param in station["params"]:
        windows = overrides.get(param["code"], [])
        buf = io.StringIO()
        for i in range(steps):
            ts = start + timedelta(seconds=i * interval_s)
            offset = i * interval_s
            value = None
            for win_start, win_end, win_value in windows:
                if win_start <= offset < win_end:
                    value = win_value
                    break
            if value is None:
                value = _value(param["code"], offset, rng)
            quality = "g" if param["lo"] <= value <= param["hi"] else "s"
            buf.write(f"{org_id},{param['id']},{ts.isoformat()},{value},{quality}\n")
            opened_rows.append(
                {"code": param["code"], "ts": ts, "v": value, "q": quality}
            )
        with cur.copy(
            "COPY telemetry.points (org_id, parameter_id, ts, value, quality) "
            "FROM STDIN WITH (FORMAT csv)"
        ) as copy:
            copy.write(buf.getvalue())
        owner_conn.commit()

    # 3. События: тот же движок, что и в транзакции приёма (rules_engine).
    # Фильтр is_backfill (ts >= now - 2×poll) отсекает старые пакеты; чтобы
    # движок оценил весь сгенерированный ряд, «сейчас» ставится на НАЧАЛО
    # ряда (cutoff = start - 2×poll — весь ряд «свежий»). При боевом приёме
    # этим же фильтром исторические пакеты событий не открывают (§8).
    rules_service.evaluate_intake(
        rules_session,
        org_id,
        str(station["id"]),
        interval_s,
        unit_by_code,
        opened_rows,
        now=start,
    )
    rules_session.commit()
    open_count = int(
        rules_session.execute(
            text(
                "SELECT count(*) FROM telemetry.threshold_events "
                "WHERE station_id = :sid AND closed_at IS NULL"
            ),
            {"sid": str(station["id"])},
        ).scalar_one()
    )
    return open_count


def _fix_operator_membership(conn: psycopg.Connection) -> None:
    """B3: убирает членство оператора платформы, оставшееся от старых сидов."""
    with conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM orgs.memberships m
            USING orgs.users u
            WHERE m.user_id = u.id AND u.is_operator
            """
        )


def _write_tokens(tokens: list[tuple[str, str, str]]):
    from common.settings import BASE_DIR

    path = BASE_DIR / "var" / "demo-station-tokens.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Ключи устройств демо-станций (показываются один раз)", ""]
    for org, station, token in tokens:
        lines.append(f"{org} | {station}\n  {token}\n")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
