"""0002: схема auth — сессии (refresh), ключи подписи JWT (JWKS), токены писем.

RLS на схему auth не включается: таблицы ограничены непрозрачными
256-битными токенами (refresh/email), а не организационным контекстом;
доступ фильтруется по user_id в коде сервиса auth. Обоснование — BASELINE §6.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-17
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

SCHEMA = "auth"


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")

    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.sessions (
            id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id      uuid NOT NULL,
            org_id       uuid,
            refresh_hash text NOT NULL UNIQUE,
            user_agent   text,
            ip           text,
            created_at   timestamptz NOT NULL DEFAULT now(),
            expires_at   timestamptz NOT NULL,
            revoked_at   timestamptz,
            rotated_from uuid
        )
        """
    )
    op.execute(f"CREATE INDEX ON {SCHEMA}.sessions (user_id)")

    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.keys (
            kid        text PRIMARY KEY,
            public_pem text NOT NULL,
            private_pem text NOT NULL,
            active     boolean NOT NULL DEFAULT true,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )

    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.email_tokens (
            id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id    uuid NOT NULL,
            kind       text NOT NULL CHECK (kind IN ('verify', 'reset')),
            token_hash text NOT NULL UNIQUE,
            expires_at timestamptz NOT NULL,
            used_at    timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(f"CREATE INDEX ON {SCHEMA}.email_tokens (user_id, kind)")

    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO platform_app")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {SCHEMA} TO platform_app")
    op.execute(f"GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA {SCHEMA} TO platform_app")
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA {SCHEMA} "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO platform_app"
    )


def downgrade() -> None:
    op.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
