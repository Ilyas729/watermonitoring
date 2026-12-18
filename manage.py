"""Управление платформой ГидроМонитор.

Команды:
    init-env   — создать .env из шаблона (генерирует секреты и пароли ролей)
    bootstrap  — создать БД platform и роли сервисов (идемпотентно)
    migrate    — применить миграции Alembic (единая цепочка, диапазон печатается
                 из alembic head — без хардкода, ревизия 5/A3)
    seed       — заполнить демо-данными (Pro + 3 Free, станции, телеметрия)
    dev        — запустить 4 сервиса локально (порты 8000-8003)
    test       — прогнать тесты pytest
    bench      — бенчмарки этапа 3 (см. tools/bench.py)
    backup     — снять резервную копию БД (pg_dump -Fc)
    restore    — восстановить БД из копии (pg_restore)

Состав сервисов (ТЗ п.1, A1): orgs 8000 (идентичность: аккаунты, организации,
сессии, JWT), equipment 8001 (станции, параметры, ключи устройств),
telemetry 8002 (приём, точки, ряды, SSE), reports 8003 (задания, PDF/XLSX).
"""
from __future__ import annotations

import argparse
import multiprocessing
import os
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

# Прикладные роли и их пароли-переменные (синхронизируются в URL сервисов).
SERVICE_ROLE_VARS = (
    ("ORGS_APP_PASSWORD", "orgs-local", "orgs_app", "ORGS_DATABASE_URL"),
    ("EQUIPMENT_APP_PASSWORD", "equipment-local", "equipment_app", "EQUIPMENT_DATABASE_URL"),
    ("TELEMETRY_APP_PASSWORD", "telemetry-local", "telemetry_app", "TELEMETRY_DATABASE_URL"),
    ("REPORTS_APP_PASSWORD", "reports-local", "reports_app", "REPORTS_DATABASE_URL"),
    ("REPORTS_WORKER_PASSWORD", "reports-worker-local", "reports_worker", "REPORTS_WORKER_DATABASE_URL"),
)


def _load_env() -> None:
    from common.settings import load_env

    load_env()


# ---------------------------------------------------------------- init-env


def cmd_init_env(args: argparse.Namespace) -> None:
    env_path = ROOT / ".env"
    if env_path.exists() and not getattr(args, "force", False):
        print("Файл .env уже существует — пропускаю (используйте --force для перезаписи)")
        return
    content = (ROOT / ".env.example").read_text(encoding="utf-8")
    content = content.replace(
        "INTERNAL_TOKEN=dev-internal-token", f"INTERNAL_TOKEN={secrets.token_urlsafe(32)}"
    )
    owner_pw = "own-" + secrets.token_hex(8)
    app_pw = "app-" + secrets.token_hex(8)
    content = content.replace("PLATFORM_OWNER_PASSWORD=owner-local", f"PLATFORM_OWNER_PASSWORD={owner_pw}")
    content = content.replace("PLATFORM_APP_PASSWORD=app-local", f"PLATFORM_APP_PASSWORD={app_pw}")
    # Пароли синхронизируются и в строках подключения: bootstrap создаёт роли
    # ровно с этими значениями (иначе migrate/services не пройдут аутентификацию).
    content = content.replace("platform_owner:owner-local@", f"platform_owner:{owner_pw}@")
    content = content.replace("platform_app:app-local@", f"platform_app:{app_pw}@")
    for var, default, role, url_var in SERVICE_ROLE_VARS:
        password = f"{role.replace('_', '-')}-{secrets.token_hex(6)}"
        content = content.replace(f"{var}={default}", f"{var}={password}")
        # .env.example содержит URL с дефолтным паролем роли — заменяем его.
        content = content.replace(
            f"{url_var}=postgresql+psycopg://{role}:{default}@",
            f"{url_var}=postgresql+psycopg://{role}:{password}@",
        )
    env_path.write_text(content, encoding="utf-8")
    print("Создан .env. Проверьте и при необходимости исправьте:")
    print("  DATABASE_ADMIN_URL — пароль пользователя postgres (задаётся при установке PostgreSQL 16)")
    print(f"  {env_path}")


# ---------------------------------------------------------------- bootstrap


def cmd_bootstrap(args: argparse.Namespace) -> None:
    _load_env()
    from tools.bootstrap import ensure_platform

    ensure_platform(
        admin_url=os.environ["DATABASE_ADMIN_URL"],
        db_name=os.environ.get("PLATFORM_DB_NAME", "platform"),
        owner_password=os.environ.get("PLATFORM_OWNER_PASSWORD", "owner-local"),
        app_password=os.environ.get("PLATFORM_APP_PASSWORD", "app-local"),
        role_passwords={
            role: os.environ.get(var, default)
            for var, default, role, _url in SERVICE_ROLE_VARS
        },
    )


# ---------------------------------------------------------------- migrate


def cmd_migrate(args: argparse.Namespace) -> None:
    _load_env()
    if not os.environ.get("MIGRATE_DATABASE_URL"):
        raise SystemExit("Не задан MIGRATE_DATABASE_URL (выполните init-env)")
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(cfg, "head")

    # Фактический диапазон ревизий — из alembic (ревизия 5, A3): от начальной
    # ревизии цепочки до head. Хардкод «(0001..0005)» убран: он врал уже на
    # 0006 и молчал бы о будущих ревизиях.
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(cfg)
    head = script.get_current_head()
    first = head
    while True:
        revision = script.get_revision(first)
        if revision.down_revision is None:
            break
        first = revision.down_revision  # линейная цепочка (BASELINE §1)
    print(f"Миграции применены ({first}..{head}).")

    # Ключ подписи JWT, если ещё нет. Запись идёт от platform_owner
    # (MIGRATE_DATABASE_URL): прикладные роли имеют доступ только к своим схемам,
    # а полный доступ к auth.keys есть лишь у orgs_app (A2).
    from sqlalchemy import create_engine, text

    from services.orgs.tokens import generate_keypair

    engine = create_engine(os.environ["MIGRATE_DATABASE_URL"])
    with engine.begin() as conn:
        count = conn.execute(text("SELECT count(*) FROM auth.keys WHERE active")).scalar_one()
        if count == 0:
            kid, private_pem, public_pem = generate_keypair()
            conn.execute(
                text(
                    "INSERT INTO auth.keys (kid, public_pem, private_pem, active) "
                    "VALUES (:kid, :pub, :pr, true)"
                ),
                {"kid": kid, "pub": public_pem, "pr": private_pem},
            )
            print(f"Создан ключ подписи JWT: kid={kid}")
    engine.dispose()
    print("Готово: bootstrap + migrate выполнены, ключ подписи на месте.")


# ---------------------------------------------------------------- seed / dev / test


def cmd_seed(args: argparse.Namespace) -> None:
    _load_env()
    from tools.seed_demo import main as seed_main

    seed_main()


def _run_service(module: str, port: int) -> None:
    import importlib

    import uvicorn

    application = importlib.import_module(module).app
    uvicorn.run(application, host="127.0.0.1", port=port, log_level=os.environ.get("LOG_LEVEL", "info").lower())


def cmd_dev(args: argparse.Namespace) -> None:
    _load_env()
    services = (
        ("services.orgs.app", int(os.environ.get("ORGS_PORT", "8000"))),
        ("services.equipment.app", int(os.environ.get("EQUIPMENT_PORT", "8001"))),
        ("services.telemetry.app", int(os.environ.get("TELEMETRY_PORT", "8002"))),
        ("services.reports.app", int(os.environ.get("REPORTS_PORT", "8003"))),
    )
    print("Запуск сервисов (Ctrl+C — остановка):")
    for module, port in services:
        print(f"  {module:<30} http://127.0.0.1:{port}  (/health, /ready, /metrics)")
    processes = []
    for module, port in services:
        proc = multiprocessing.Process(target=_run_service, args=(module, port), daemon=False)
        proc.start()
        processes.append(proc)
    try:
        for proc in processes:
            proc.join()
    except KeyboardInterrupt:
        print("\nОстанавливаю сервисы…")
        for proc in processes:
            proc.terminate()
        for proc in processes:
            proc.join(timeout=10)


def cmd_test(args: argparse.Namespace) -> None:
    _load_env()
    sys.exit(
        subprocess.call([sys.executable, "-m", "pytest", "tests", "-q", "--tb=short"], cwd=str(ROOT))
    )


# ---------------------------------------------------------------- bench / backup / restore


def cmd_bench(args: argparse.Namespace) -> None:
    _load_env()
    from tools.bench import main as bench_main

    bench_main(args)


def cmd_backup(args: argparse.Namespace) -> None:
    _load_env()
    from tools.backup import main as backup_main

    backup_main(getattr(args, "out", None))


def cmd_restore(args: argparse.Namespace) -> None:
    _load_env()
    from tools.backup import restore_main

    restore_main(getattr(args, "path", None))


# ---------------------------------------------------------------- CLI


def main() -> None:
    parser = argparse.ArgumentParser(prog="manage.py", description="Управление платформой ГидроМонитор")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-env").add_argument("--force", action="store_true")
    sub.add_parser("bootstrap")
    sub.add_parser("migrate")
    sub.add_parser("seed")

    sub.add_parser("dev")
    sub.add_parser("test")

    bench = sub.add_parser("bench")
    bench.add_argument("--seed", action="store_true", help="заполнить бенчмарк-данными (7.5 млн строк)")
    bench.add_argument("--run", action="store_true", help="прогнать замеры и записать docs/results/*")

    backup = sub.add_parser("backup")
    backup.add_argument("--out", default=None)

    restore = sub.add_parser("restore")
    restore.add_argument("--path", required=True)

    args = parser.parse_args()
    if args.command == "init-env":
        cmd_init_env(args)
    elif args.command == "bootstrap":
        cmd_bootstrap(args)
    elif args.command == "migrate":
        cmd_migrate(args)
    elif args.command == "seed":
        cmd_seed(args)
    elif args.command == "dev":
        cmd_dev(args)
    elif args.command == "test":
        cmd_test(args)
    elif args.command == "bench":
        cmd_bench(args)
    elif args.command == "backup":
        cmd_backup(args)
    elif args.command == "restore":
        cmd_restore(args)


if __name__ == "__main__":
    main()
