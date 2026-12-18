"""0003: схема telemetry — станции, параметры, точки, журнал приёма, RLS, функции оператора.

Точки денормализуют org_id для прямого применения RLS (стандартная практика
изоляции арендаторов), PK (parameter_id, ts) даёт идемпотентный upsert приёма.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

SCHEMA = "telemetry"


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")

    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.stations (
            id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id             uuid NOT NULL REFERENCES orgs.organizations(id) ON DELETE CASCADE,
            code               text NOT NULL,
            name               text NOT NULL,
            status             text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
            expected_interval_s int NOT NULL DEFAULT 60,
            token_hash         text NOT NULL UNIQUE,
            settings           jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            created_at         timestamptz NOT NULL DEFAULT now(),
            disabled_at        timestamptz,
            deleted_at         timestamptz,
            UNIQUE (org_id, code)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.parameters (
            id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id     uuid NOT NULL,
            station_id uuid NOT NULL REFERENCES {SCHEMA}.stations(id) ON DELETE CASCADE,
            code       text NOT NULL,
            unit       text NOT NULL,
            min_value  double precision,
            max_value  double precision,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (station_id, code)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.points (
            org_id        uuid NOT NULL,
            parameter_id  uuid NOT NULL REFERENCES {SCHEMA}.parameters(id) ON DELETE CASCADE,
            ts            timestamptz NOT NULL,
            value         double precision NOT NULL,
            quality       char(1) NOT NULL DEFAULT 'g' CHECK (quality IN ('g', 's')),
            PRIMARY KEY (parameter_id, ts)
        )
        """
    )
    op.execute(f"CREATE INDEX ON {SCHEMA}.points (org_id, ts DESC)")
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.intake_batches (
            id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            org_id      uuid NOT NULL,
            station_id  uuid NOT NULL,
            received_at timestamptz NOT NULL DEFAULT now(),
            points      int NOT NULL,
            upserted    int NOT NULL,
            rejected    int NOT NULL,
            duration_ms int NOT NULL
        )
        """
    )
    op.execute(f"CREATE INDEX ON {SCHEMA}.intake_batches (received_at DESC)")

    # ---------- RLS ----------
    for table in ("stations", "parameters", "points", "intake_batches"):
        op.execute(f"ALTER TABLE {SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY org_isolation ON {SCHEMA}.{table}
            FOR ALL
            USING (org_id = orgs.rls_ctx_org())
            WITH CHECK (org_id = orgs.rls_ctx_org())
            """
        )

    # ---------- Функции ----------
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.find_station_by_token(p_token_hash text)
        RETURNS TABLE (id uuid, org_id uuid, code text, name text, status text, expected_interval_s int)
        LANGUAGE sql SECURITY DEFINER
        SET search_path = {SCHEMA}, pg_temp
        AS $$
            SELECT s.id, s.org_id, s.code, s.name, s.status, s.expected_interval_s
            FROM {SCHEMA}.stations s
            WHERE s.token_hash = p_token_hash AND s.deleted_at IS NULL;
        $$;
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.operator_stats(p_hours int DEFAULT 24)
        RETURNS TABLE (
            org_id uuid, org_name text,
            stations_total bigint, stations_active bigint,
            points_period bigint, points_prev bigint,
            avg_completeness double precision
        )
        LANGUAGE sql SECURITY DEFINER
        SET search_path = {SCHEMA}, orgs, pg_temp
        AS $$
            WITH stat AS (
                SELECT s.id, s.org_id, s.expected_interval_s, s.created_at,
                       COALESCE(s.disabled_at, now()) AS win_to
                FROM telemetry.stations s
                WHERE s.deleted_at IS NULL
            ),
            recent AS (
                SELECT p.org_id, pr.station_id, count(*) AS pts
                FROM telemetry.points p
                JOIN telemetry.parameters pr ON pr.id = p.parameter_id
                WHERE p.ts > now() - make_interval(hours => p_hours)
                GROUP BY p.org_id, pr.station_id
            ),
            prev AS (
                SELECT p.org_id, pr.station_id, count(*) AS pts
                FROM telemetry.points p
                JOIN telemetry.parameters pr ON pr.id = p.parameter_id
                WHERE p.ts BETWEEN now() - make_interval(hours => 2 * p_hours)
                               AND now() - make_interval(hours => p_hours)
                GROUP BY p.org_id, pr.station_id
            ),
            per_station AS (
                SELECT st.id AS sid, st.org_id AS sorg,
                       COALESCE(r.pts, 0) AS pts,
                       GREATEST(1.0, floor(extract(epoch FROM (st.win_to - greatest(
                            now() - make_interval(hours => p_hours), st.created_at)))
                            / st.expected_interval_s)::float
                            * (SELECT count(*) FROM telemetry.parameters pp WHERE pp.station_id = st.id)
                       ) AS expected
                FROM stat st
                LEFT JOIN recent r ON r.station_id = st.id
            )
            SELECT o.id AS org_id, o.name AS org_name,
                   count(ps.sid) AS stations_total,
                   count(ps.sid) FILTER (WHERE ps.pts > 0) AS stations_active,
                   COALESCE(sum(ps.pts), 0) AS points_period,
                   COALESCE((SELECT sum(pv.pts) FROM prev pv
                             JOIN telemetry.stations st2 ON st2.id = pv.station_id
                             WHERE st2.org_id = o.id AND st2.deleted_at IS NULL), 0) AS points_prev,
                   COALESCE(avg(least(1.0, ps.pts / ps.expected)) FILTER (WHERE ps.expected > 0), 0) AS avg_completeness
            FROM orgs.organizations o
            LEFT JOIN per_station ps ON ps.sorg = o.id
            WHERE o.deleted_at IS NULL
            GROUP BY o.id, o.name
            ORDER BY o.name;
        $$;
        """
    )

    # ---------- Права ----------
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO platform_app")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {SCHEMA} TO platform_app")
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {SCHEMA} TO platform_app")
    op.execute(f"GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA {SCHEMA} TO platform_app")
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA {SCHEMA} "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO platform_app"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA {SCHEMA} "
        "GRANT USAGE, SELECT ON SEQUENCES TO platform_app"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA {SCHEMA} "
        "GRANT EXECUTE ON FUNCTIONS TO platform_app"
    )


def downgrade() -> None:
    op.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
