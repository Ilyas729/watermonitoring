"""Резервное копирование и восстановление БД платформы (pg_dump / pg_restore).

manage.py backup / manage.py restore --path <файл.dump>
Бинарники ищутся в PATH или в PG_BIN_DIR (Windows: каталог bin EDB-сборки).
"""
from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from common.settings import BASE_DIR


def _bin(name: str) -> str:
    """Каталог бинарников: PG_BIN_DIR -> PATH -> бандл pgserver (ревизия 5:
    нативный запуск без установки PostgreSQL в PATH — Windows/сандбокс)."""
    pg_bin = os.environ.get("PG_BIN_DIR")
    if pg_bin:
        return str(Path(pg_bin) / name)
    if shutil.which(name):
        return name
    try:
        import pgserver  # noqa: PLC0415 - опциональный источник бинарников

        candidate = Path(pgserver.__file__).parent / "pginstall" / "bin" / name
        if candidate.exists():
            return str(candidate)
    except ImportError:
        pass
    return name


def main(out: str | None = None) -> None:
    # Дамп снимается от роли-владельца БД (platform_owner, MIGRATE_DATABASE_URL):
    # у роли приложения (platform_app, RLS) нет прав на служебную public.alembic_version,
    # и pg_dump от неё падает с "permission denied".
    # Это же соглашение использует restore-smoke в CI (pg_dump -U platform_owner).
    url = make_url(os.environ["MIGRATE_DATABASE_URL"])
    path = Path(out) if out else BASE_DIR / "var" / "backups" / f"platform-{datetime.now():%Y%m%d-%H%M%S}.dump"
    path.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PGPASSWORD": str(url.password or "")}
    subprocess.run(
        [
            _bin("pg_dump"), "-h", url.host or "localhost", "-p", str(url.port or 5432),
            "-U", url.username or "platform_app", "-Fc", "-d", url.database or "platform",
            "-f", str(path),
        ],
        check=True,
        env=env,
    )
    print(f"Копия сохранена: {path} ({path.stat().st_size:,} байт)")


def restore_main(path: str | None) -> None:
    if not path:
        raise SystemExit("Укажите файл: manage.py restore --path <файл.dump>")
    dump = Path(path)
    if not dump.is_file():
        raise SystemExit(f"Файл не найден: {dump}")

    admin = make_url(os.environ["DATABASE_ADMIN_URL"])
    # Имя БД берём из MIGRATE_DATABASE_URL: единой DATABASE_URL больше нет
    # (подключения по сервисам после A2).
    owner = make_url(os.environ["MIGRATE_DATABASE_URL"])
    db_name = owner.database or "platform"

    # Роли сервисов создаются ДО pg_restore: дамп содержит GRANT'ы этим ролям,
    # и без них restore сыплет ошибки «role does not exist» (права backup).
    from tools.bootstrap import ensure_platform

    # admin_url — исходная строка окружения: str(make_url(...)) маскирует
    # пароль как «***» (SQLAlchemy 2.x), и ensure_platform падает на
    # аутентификации (ревизия 5, BASELINE §22 п. 31).
    ensure_platform(
        admin_url=os.environ["DATABASE_ADMIN_URL"],
        db_name=db_name,
        owner_password=os.environ.get("PLATFORM_OWNER_PASSWORD", "owner-local"),
        app_password=os.environ.get("PLATFORM_APP_PASSWORD", "app-local"),
        role_passwords={
            "orgs_app": os.environ.get("ORGS_APP_PASSWORD", "orgs-local"),
            "equipment_app": os.environ.get("EQUIPMENT_APP_PASSWORD", "equipment-local"),
            "telemetry_app": os.environ.get("TELEMETRY_APP_PASSWORD", "telemetry-local"),
            "reports_app": os.environ.get("REPORTS_APP_PASSWORD", "reports-local"),
            "reports_worker": os.environ.get("REPORTS_WORKER_PASSWORD", "reports-worker-local"),
        },
    )

    # Пересоздаём базу (с FORCE — отключает активные подключения)
    engine = create_engine(admin.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{db_name}" OWNER platform_owner'))
    engine.dispose()

    owner = make_url(os.environ["MIGRATE_DATABASE_URL"])
    env = {**os.environ, "PGPASSWORD": str(owner.password or "")}
    subprocess.run(
        [
            _bin("pg_restore"), "-h", owner.host or "localhost", "-p", str(owner.port or 5432),
            "-U", owner.username or "platform_owner", "-d", db_name, "--no-password", str(dump),
        ],
        check=True,
        env=env,
    )
    print(f"База восстановлена из {dump}")
    print("Проверка: python manage.py test  или  curl http://127.0.0.1:8000/ready")
