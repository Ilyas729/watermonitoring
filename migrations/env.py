"""Alembic env: единая цепочка миграций всех схем (orgs -> auth -> equipment -> telemetry -> reports).

Подключение берётся из переменной окружения MIGRATE_DATABASE_URL (роль
platform_owner — владелец схем и функций SECURITY DEFINER, RLS для него
не принудительна, что и требуется для миграций).
"""
import os

from alembic import context
from sqlalchemy import engine_from_config, pool


def _db_url() -> str:
    url = os.environ.get("MIGRATE_DATABASE_URL", "")
    if not url:
        raise RuntimeError("Не задана переменная окружения MIGRATE_DATABASE_URL")
    return url


def run_migrations_offline() -> None:
    context.configure(url=_db_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    configuration = context.config.get_section(context.config.config_ini_section, {})
    configuration["sqlalchemy.url"] = _db_url()
    connectable = engine_from_config(configuration, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
