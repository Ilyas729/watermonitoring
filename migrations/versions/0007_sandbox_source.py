"""0007: источник точки device|sandbox (BASELINE §6, §19.7, ревизия 5 / B2).

telemetry.points.source: enum 'device' | 'sandbox', по умолчанию 'device' —
все существующие точки становятся устройством. Песочница портала отправляет
тестовые пакеты с авторизацией пользователя (канал определяется заголовками,
BASELINE §6): такие точки исключаются из агрегатов, порогов и отчётов
по умолчанию (инвариант §19.7) и не перезаписывают данные устройства
(ON CONFLICT DO NOTHING в канале песочницы).

Доменное ядро §8/§9 (правила/события/нормативы, миграция 0006) не трогается.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-19
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE telemetry.points
        ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'device'
        CHECK (source IN ('device', 'sandbox'))
        """
    )
    op.execute(
        "COMMENT ON COLUMN telemetry.points.source IS "
        "'канал приёма: device — станции/имитатор, sandbox — песочница портала (§6, §19.7)'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE telemetry.points DROP COLUMN IF EXISTS source")
