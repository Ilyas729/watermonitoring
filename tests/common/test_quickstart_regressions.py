"""Регрессии быстрого старта и seed: B1/B3, синхронизация паролей init-env,
бэкап/восстановление с ролями.

Ревизия 5 (A1, BASELINE §22 п. 31):
- test_1: init-env выполняется на КОПИИ .env во временном каталоге; в finally
  проверяется, что боевой .env не изменён, а пароли ролей соответствуют .env
  (ensure_platform идемпотентен) — боевой .env и кластер не трогаются;
- test_2/test_3: ensure_platform вызывается с паролями из .env (как conftest),
  URL строятся хелперами conftest (url_for_db) — литералы «*-local», из-за
  которых прогон падал каскадом на 125 ошибок, удалены.
"""
from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

import psycopg
import pytest

from tests.conftest import (
    ADMIN_URL,
    EQUIPMENT_URL,
    ORG_URL,
    OWNER_URL,
    TELEMETRY_URL,
    env_password,
    role_passwords_from_env,
    url_as_psycopg,
    url_for_db,
)

pytestmark = pytest.mark.common


def test_1_init_env_syncs_all_role_passwords(tmp_path: Path, monkeypatch) -> None:
    """init-env: пароли ролей синхронизированы в строках подключений (A2).

    Выполняется на копии в tmp_path: боевой .env и кластер не затрагиваются
    (управляющий файл manage.py указывает на tmp_path через monkeypatch)."""
    import manage

    repo_env_path = manage.ROOT / ".env"
    env_before = repo_env_path.read_bytes() if repo_env_path.exists() else None
    env_sha_before = hashlib.sha256(env_before).hexdigest() if env_before is not None else None

    example = tmp_path / ".env.example"
    example.write_text((manage.ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(manage, "ROOT", tmp_path)

    class Args:
        force = True

    try:
        manage.cmd_init_env(Args())

        env: dict[str, str] = {}
        for line in (tmp_path / ".env").read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                key, _, value = line.partition("=")
                env[key.strip()] = value.strip()

        pairs = [
            ("ORGS_APP_PASSWORD", "ORGS_DATABASE_URL", "orgs_app"),
            ("EQUIPMENT_APP_PASSWORD", "EQUIPMENT_DATABASE_URL", "equipment_app"),
            ("TELEMETRY_APP_PASSWORD", "TELEMETRY_DATABASE_URL", "telemetry_app"),
            ("REPORTS_APP_PASSWORD", "REPORTS_DATABASE_URL", "reports_app"),
            ("REPORTS_WORKER_PASSWORD", "REPORTS_WORKER_DATABASE_URL", "reports_worker"),
            ("PLATFORM_OWNER_PASSWORD", "MIGRATE_DATABASE_URL", "platform_owner"),
        ]
        for password_var, url_var, role in pairs:
            password = env[password_var]
            url = env[url_var]
            assert f"{role}:{password}@" in url, f"{password_var} не синхронизирован в {url_var}"
        assert env["INTERNAL_TOKEN"] != "dev-internal-token"
    finally:
        # Боевой .env не тронут init-env'ом из tmp_path (управляющий ROOT был
        # подменён) — сверяем по хэшу; пароли ролей гарантированно
        # соответствуют .env (идемпотентный ALTER ROLE, A1).
        env_after = repo_env_path.read_bytes() if repo_env_path.exists() else None
        env_sha_after = hashlib.sha256(env_after).hexdigest() if env_after is not None else None
        assert env_sha_after == env_sha_before, "боевой .env изменён во время теста"
        from tools.bootstrap import ensure_platform

        ensure_platform(
            ADMIN_URL,
            os.environ.get("PYTEST_DB_NAME", "platform_test"),
            env_password("PLATFORM_OWNER_PASSWORD"),
            env_password("PLATFORM_APP_PASSWORD"),
            role_passwords=role_passwords_from_env(),
        )


def test_2_seed_demo_b1_b3_fixtures(tmp_path: Path, monkeypatch) -> None:
    """Сид в отдельной БД: e-mail подтверждён у обоих (B1), оператор БЕЗ
    членства в организациях (B3). ensure_platform и URL — из .env через
    conftest (раньше литералы owner-local/orgs-local перезаписывали пароли
    ролей кластера и валили остальные тесты)."""
    from sqlalchemy import create_engine, text

    from tools.bootstrap import ensure_platform

    db_name = f"platform_seedtest_{uuid.uuid4().hex[:6]}"

    engine = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}" OWNER platform_owner'))
    engine.dispose()
    # Пароли — из .env (как у conftest), НЕ литералы: после теста роли
    # кластера остаются синхронизированными с .env.
    ensure_platform(
        ADMIN_URL,
        db_name,
        env_password("PLATFORM_OWNER_PASSWORD"),
        env_password("PLATFORM_APP_PASSWORD"),
        role_passwords=role_passwords_from_env(),
    )

    try:
        monkeypatch.setenv("MIGRATE_DATABASE_URL", url_for_db(OWNER_URL, db_name))
        monkeypatch.setenv("ORGS_DATABASE_URL", url_for_db(ORG_URL, db_name))
        monkeypatch.setenv("EQUIPMENT_DATABASE_URL", url_for_db(EQUIPMENT_URL, db_name))
        monkeypatch.setenv("TELEMETRY_DATABASE_URL", url_for_db(TELEMETRY_URL, db_name))

        from alembic import command
        from alembic.config import Config

        cfg = Config("alembic.ini")
        cfg.set_main_option("script_location", "migrations")
        command.upgrade(cfg, "head")

        from tools.seed_demo import main as seed_main

        seed_main()

        with psycopg.connect(url_as_psycopg(url_for_db(OWNER_URL, db_name))) as conn, conn.cursor() as cur:
            # B1: подтверждённые e-mail у обоих демо-пользователей
            cur.execute(
                "SELECT count(*) FROM orgs.users "
                "WHERE email IN ('demo@gidro.ru', 'operator@gidro.ru') AND email_verified_at IS NULL"
            )
            assert cur.fetchone()[0] == 0
            # B3: у оператора платформы нет членств
            cur.execute(
                "SELECT count(*) FROM orgs.memberships m JOIN orgs.users u ON u.id = m.user_id "
                "WHERE u.is_operator"
            )
            assert cur.fetchone()[0] == 0
            # Станции в схеме equipment, ключи в device_keys
            cur.execute("SELECT count(*) FROM equipment.stations")
            assert cur.fetchone()[0] == 12
            cur.execute("SELECT count(*) FROM equipment.device_keys WHERE status = 'active'")
            assert cur.fetchone()[0] == 12
            # Точки перенесённого сида на месте
            cur.execute("SELECT count(*) FROM telemetry.points")
            assert cur.fetchone()[0] > 300_000
            # Ревизия 3 (§8/§9): питьевой профиль заполнен, станции с профилем,
            # правила из профиля, демо-события движка, QC-глитч за физ. диапазоном
            cur.execute(
                "SELECT count(*) FROM telemetry.normative_values nv "
                "JOIN telemetry.normative_profiles np ON np.id = nv.profile_id "
                "WHERE np.code = 'drinking'"
            )
            assert cur.fetchone()[0] >= 4
            cur.execute(
                "SELECT count(*) FROM equipment.stations "
                "WHERE normative_profile = 'drinking' AND rules_applied"
            )
            assert cur.fetchone()[0] == 12
            cur.execute("SELECT count(*) FROM telemetry.threshold_rules")
            assert cur.fetchone()[0] >= 30  # ph/turb/do/ec на Pro + ph на Free
            cur.execute(
                "SELECT count(*) FROM telemetry.threshold_events WHERE closed_at IS NULL"
            )
            assert cur.fetchone()[0] >= 1  # дефицит O₂ на «Москва-2» (§5)
            cur.execute(
                "SELECT count(*) FROM telemetry.points WHERE quality = 's'"
            )
            assert cur.fetchone()[0] >= 3  # выброс мутности «Ока-7» (QC, §8)
            # физический диапазон pH — 0–14 (норматив 6–9 живёт в правиле)
            cur.execute(
                "SELECT min_value, max_value FROM equipment.parameters "
                "WHERE code = 'ph' LIMIT 1"
            )
            lo, hi = cur.fetchone()
            assert lo == 0.0 and hi == 14.0

        # Повторный сид идемпотентен и чинит старые данные (B3-чистка).
        seed_main()
    finally:
        engine = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
        engine.dispose()


def test_3_backup_restore_with_roles(tmp_path: Path, monkeypatch) -> None:
    """Бэкап/восстановление: роли пересоздаются перед pg_restore (права backup).
    URL — из conftest (url_for_db): пароли .env, литералы удалены (A1)."""
    from tools.backup import main as backup_main
    from tools.backup import restore_main

    db_name = f"platform_backuptest_{uuid.uuid4().hex[:6]}"

    from sqlalchemy import create_engine, text

    engine = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}" OWNER platform_owner'))
    engine.dispose()

    try:
        # Дамп снимается от platform_owner (url_for_db), DATABASE_URL для
        # органайзера дампа — orgs_app из conftest (литералов больше нет).
        monkeypatch.setenv("DATABASE_ADMIN_URL", ADMIN_URL)
        monkeypatch.setenv("MIGRATE_DATABASE_URL", url_for_db(OWNER_URL, db_name))
        monkeypatch.setenv("DATABASE_URL", url_for_db(ORG_URL, db_name))
        monkeypatch.setenv("PG_BIN_DIR", os.environ.get("PG_BIN_DIR", ""))

        from alembic import command
        from alembic.config import Config

        cfg = Config("alembic.ini")
        cfg.set_main_option("script_location", "migrations")
        command.upgrade(cfg, "head")

        # Контрольные данные
        with psycopg.connect(url_as_psycopg(url_for_db(OWNER_URL, db_name))) as conn, conn.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS public.check_marker (id int)")
            conn.commit()

        dump = tmp_path / "backup.dump"
        backup_main(str(dump))
        assert dump.stat().st_size > 1024

        restore_main(str(dump))

        with psycopg.connect(url_as_psycopg(url_for_db(OWNER_URL, db_name))) as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'check_marker'")
            assert cur.fetchone() is not None  # данные восстановлены
    finally:
        engine = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
        engine.dispose()
