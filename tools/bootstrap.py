"""Создание БД platform и ролей БД по сервисам (идемпотентно, A2).

Роли:
- platform_owner — владелец БД и схем (миграции, бэкапы, бенчмарк);
- platform_app  — платформенный слой; грантов на схемы сервисов не имеет
  (после 0005), оставлен для совместимости окружений;
- orgs_app / equipment_app / telemetry_app / reports_app — прикладные роли
  с грантами только на свою схему (строгий RLS);
- reports_worker — роль воркера очереди отчётов (пермиссивный доступ к
  reports.jobs, таймаут 60 с).

Повторный запуск безопасен: роли создаются или получают актуальный пароль,
существующие данные не затрагиваются.
"""
from __future__ import annotations

from sqlalchemy import create_engine, text

# Роль -> имя переменной с паролем (значения передаёт вызывающая сторона).
APP_ROLES = (
    "orgs_app",
    "equipment_app",
    "telemetry_app",
    "reports_app",
    "reports_worker",
)


def _role_sql(name: str, password: str) -> str:
    return f"""
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{name}') THEN
        CREATE ROLE {name} LOGIN PASSWORD '{password}';
    ELSE
        ALTER ROLE {name} LOGIN PASSWORD '{password}';
    END IF;
"""


def ensure_platform(
    admin_url: str,
    db_name: str,
    owner_password: str,
    app_password: str,
    role_passwords: dict[str, str] | None = None,
) -> None:
    """Создаёт роли и БД (владелец БД — platform_owner, миграции идут от него).

    role_passwords — пароли прикладных ролей (orgs_app, ...). Роли, которых
    нет в словаре, получают пароль по умолчанию '<role>-local'.
    """
    passwords = dict(role_passwords or {})
    for role in APP_ROLES:
        passwords.setdefault(role, f"{role.replace('_', '-')}-local")

    parts = [
        "DO $$\nBEGIN",
        _role_sql("platform_owner", owner_password),
        _role_sql("platform_app", app_password),
    ]
    parts.extend(_role_sql(role, passwords[role]) for role in APP_ROLES)
    parts.append("END\n$$;")
    roles_sql = "\n".join(parts)

    if set(owner_password + app_password + "".join(passwords.values())).intersection("'\""):
        raise SystemExit("Пароли ролей не должны содержать кавычки")

    engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text(roles_sql))
        exists = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": db_name}
        ).first()
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{db_name}" OWNER platform_owner'))
            print(f"Создана база данных {db_name} (владелец platform_owner)")
        else:
            print(f"База данных {db_name} уже существует — пропускаю")
        print("Роли готовы: platform_owner, platform_app, " + ", ".join(APP_ROLES))
    engine.dispose()
    print("Дальше: python manage.py migrate")
