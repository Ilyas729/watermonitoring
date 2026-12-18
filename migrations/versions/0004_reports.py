"""0004: схема reports — очередь заданий генерации отчётов + воркер-функции.

Очередь на таблице (FOR UPDATE SKIP LOCKED) без пятого сервиса и общей
таблицы аудита — по решению BASELINE §22/J-7.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

SCHEMA = "reports"


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")

    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.jobs (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id      uuid NOT NULL REFERENCES orgs.organizations(id) ON DELETE CASCADE,
            kind        text NOT NULL CHECK (kind IN (
                            'pdf_station_daily', 'pdf_station_period',
                            'pdf_org_summary', 'pdf_gaps', 'xlsx_series')),
            params      jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            status      text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed')),
            created_by  uuid,
            created_at  timestamptz NOT NULL DEFAULT now(),
            started_at  timestamptz,
            finished_at timestamptz,
            worker      text,
            file_path   text,
            file_size   bigint,
            error       text,
            duration_ms int
        )
        """
    )
    op.execute(f"CREATE INDEX ON {SCHEMA}.jobs (org_id, created_at DESC)")

    op.execute(f"ALTER TABLE {SCHEMA}.jobs ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY org_isolation ON {SCHEMA}.jobs
        FOR ALL
        USING (org_id = orgs.rls_ctx_org())
        WITH CHECK (org_id = orgs.rls_ctx_org())
        """
    )

    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.claim_job(p_worker text)
        RETURNS TABLE (id uuid, org_id uuid, kind text, params jsonb, created_by uuid, created_at timestamptz)
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = {SCHEMA}, pg_temp
        AS $$
        DECLARE v_id uuid;
        BEGIN
            SELECT j.id INTO v_id
            FROM {SCHEMA}.jobs j
            WHERE j.status = 'queued'
            ORDER BY j.created_at
            LIMIT 1
            FOR UPDATE SKIP LOCKED;
            IF v_id IS NULL THEN
                RETURN;
            END IF;
            UPDATE {SCHEMA}.jobs AS jj
            SET status = 'running', started_at = now(), worker = p_worker
            WHERE jj.id = v_id;
            RETURN QUERY
            SELECT j.id, j.org_id, j.kind, j.params, j.created_by, j.created_at
            FROM {SCHEMA}.jobs j WHERE j.id = v_id;
        END;
        $$;
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.finish_job(
            p_id uuid, p_status text, p_file text, p_error text,
            p_file_size bigint, p_duration_ms int
        )
        RETURNS void
        LANGUAGE sql SECURITY DEFINER
        SET search_path = {SCHEMA}, pg_temp
        AS $$
            UPDATE {SCHEMA}.jobs AS j
            SET status = p_status,
                finished_at = now(),
                file_path = p_file,
                error = p_error,
                file_size = p_file_size,
                duration_ms = p_duration_ms
            WHERE j.id = p_id;
        $$;
        """
    )

    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO platform_app")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {SCHEMA} TO platform_app")
    op.execute(f"GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA {SCHEMA} TO platform_app")
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA {SCHEMA} "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO platform_app"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA {SCHEMA} "
        "GRANT EXECUTE ON FUNCTIONS TO platform_app"
    )


def downgrade() -> None:
    op.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
