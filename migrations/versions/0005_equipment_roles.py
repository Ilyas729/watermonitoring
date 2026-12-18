"""0005: ВАРИАНТ 2+ — сервис equipment, роли по сервисам, device_keys, аудит, квоты.

Ключевые изменения (журнал BASELINE §22, записи J-11..J-13):
1. Схема equipment: станции и параметры переезжают из telemetry
   (SET SCHEMA с сохранением данных; FK telemetry.points остаётся валидным —
   ограничения ссылаются на OID таблицы, а не на её имя).
2. device_keys: ключи станций отдельной таблицей (хэш, префикс,
   active/grace/revoked, grace_until 72 ч); токен из stations.token_hash
   переносится в device_keys, столбец удаляется.
3. Роли по сервисам (orgs_app / equipment_app / telemetry_app / reports_app /
   reports_worker) вместо единой platform_app; platform_app лишается грантов
   на схемы (остаётся платформенному слою), гранты только по своей схеме.
4. Роль 'admin' в membership переименована в 'operator' (матрица ролей BASELINE).
5. reports.jobs: params_hash + частичный уникальный индекс активных заданий —
   идемпотентность создания отчёта (двойное нажатие не создаёт второе задание).
6. auth.sessions.family_id — отзыв семейства refresh-токенов при повторном
   использовании (BASELINE §7).
7. Аудит-таблицы в схемах equipment / telemetry / reports + orgs.platform_audit
   (действия оператора платформы, вне RLS) — журнал без общей таблицы (§3).
8. telemetry.intake_batches.new_points — счётчик квоты сообщений (дубликаты
   не расходуют квоту, BASELINE §6).

Порядок применения для существующей установки: bootstrap (создаёт роли) ->
migrate (эта ревизия переносит данные). Роли создаются и здесь (DO-блок,
без пароля) — чтобы миграция не зависела от порядка.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-18
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

SERVICE_ROLES = ("orgs_app", "equipment_app", "telemetry_app", "reports_app", "reports_worker")


def _ensure_roles() -> None:
    """Роли сервисов создаются без пароля; пароли выставляет bootstrap."""
    statements = [
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN
                CREATE ROLE {role} LOGIN;
            END IF;
        END
        $$;
        """
        for role in SERVICE_ROLES
    ]
    for statement in statements:
        op.execute(statement)


def upgrade() -> None:
    _ensure_roles()

    # ---------- 1. Схема equipment и перенос станций ----------
    op.execute("CREATE SCHEMA IF NOT EXISTS equipment")
    op.execute("ALTER TABLE telemetry.stations SET SCHEMA equipment")
    op.execute("ALTER TABLE telemetry.parameters SET SCHEMA equipment")

    # ---------- 2. device_keys ----------
    op.execute(
        """
        CREATE TABLE equipment.device_keys (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id      uuid NOT NULL REFERENCES orgs.organizations(id) ON DELETE CASCADE,
            station_id  uuid NOT NULL REFERENCES equipment.stations(id) ON DELETE CASCADE,
            key_prefix  text NOT NULL,
            key_hash    text NOT NULL UNIQUE,
            status      text NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'grace', 'revoked')),
            grace_until timestamptz,
            created_at  timestamptz NOT NULL DEFAULT now(),
            last_used_at timestamptz,
            revoked_at  timestamptz
        )
        """
    )
    op.execute("CREATE INDEX ON equipment.device_keys (station_id)")
    # Существующие токены станций становятся активными device-ключами.
    op.execute(
        """
        INSERT INTO equipment.device_keys (org_id, station_id, key_prefix, key_hash, status)
        SELECT s.org_id, s.id, 'st-' || left(s.token_hash, 8), s.token_hash, 'active'
        FROM equipment.stations s
        WHERE s.token_hash IS NOT NULL
        """
    )
    op.execute("ALTER TABLE equipment.stations DROP COLUMN token_hash")

    op.execute("ALTER TABLE equipment.device_keys ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY org_isolation ON equipment.device_keys
        FOR ALL
        USING (org_id = orgs.rls_ctx_org())
        WITH CHECK (org_id = orgs.rls_ctx_org())
        """
    )

    # Резолв ключа устройства для приёма телеметрии (equipment ← telemetry).
    op.execute("DROP FUNCTION IF EXISTS telemetry.find_station_by_token(text)")
    op.execute(
        """
        CREATE FUNCTION equipment.find_device_by_key(p_key_hash text)
        RETURNS TABLE (
            station_id uuid, org_id uuid, code text, name text, status text,
            expected_interval_s int, key_status text, grace_until timestamptz
        )
        LANGUAGE sql SECURITY DEFINER
        SET search_path = equipment, pg_temp
        AS $$
            SELECT s.id, s.org_id, s.code, s.name, s.status, s.expected_interval_s,
                   k.status, k.grace_until
            FROM equipment.device_keys k
            JOIN equipment.stations s ON s.id = k.station_id
            WHERE k.key_hash = p_key_hash
              AND s.deleted_at IS NULL
              AND k.status IN ('active', 'grace');
        $$;
        """
    )
    # Параметры станции для резолва: вызов идёт до появления RLS-контекста
    # (единственный «кредит» вызова — знание ключа устройства).
    op.execute(
        """
        CREATE FUNCTION equipment.station_params_def(p_station uuid)
        RETURNS TABLE (id uuid, code text, unit text,
                       min_value double precision, max_value double precision)
        LANGUAGE sql SECURITY DEFINER
        SET search_path = equipment, pg_temp
        AS $$
            SELECT p.id, p.code, p.unit, p.min_value, p.max_value
            FROM equipment.parameters p
            WHERE p.station_id = p_station
            ORDER BY p.code;
        $$;
        """
    )

    # Список организаций с тарифами для retention-джоба и квот (SECURITY
    # DEFINER: organizations под RLS, вызов идёт без орг-контекста).
    op.execute(
        """
        CREATE FUNCTION orgs.list_orgs_brief()
        RETURNS TABLE (org_id uuid, name text, slug text, tariff text)
        LANGUAGE sql SECURITY DEFINER
        SET search_path = orgs, pg_temp
        AS $$
            SELECT o.id, o.name, o.slug, o.tariff
            FROM orgs.organizations o
            WHERE o.deleted_at IS NULL
            ORDER BY o.name;
        $$;
        """
    )

    # ---------- 3. Аудит по схемам + платформенный аудит ----------
    for schema in ("equipment", "telemetry", "reports"):
        op.execute(
            f"""
            CREATE TABLE {schema}.audit_log (
                id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                org_id     uuid NOT NULL REFERENCES orgs.organizations(id) ON DELETE CASCADE,
                user_id    uuid,
                action     text NOT NULL,
                entity     text NOT NULL,
                entity_id  text,
                payload    jsonb NOT NULL DEFAULT '{{}}'::jsonb,
                created_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        op.execute(f"CREATE INDEX ON {schema}.audit_log (org_id, created_at DESC)")
        op.execute(f"ALTER TABLE {schema}.audit_log ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY org_isolation ON {schema}.audit_log
            FOR ALL
            USING (org_id = orgs.rls_ctx_org())
            WITH CHECK (org_id = orgs.rls_ctx_org())
            """
        )

    op.execute(
        """
        CREATE TABLE orgs.platform_audit (
            id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            user_id    uuid,
            action     text NOT NULL,
            entity     text NOT NULL,
            entity_id  text,
            payload    jsonb NOT NULL DEFAULT '{}'::jsonb,
            ip         text,
            user_agent text,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX ON orgs.platform_audit (created_at DESC)")

    # ---------- 4. Роль admin -> operator ----------
    # Сначала снимаем старые CHECK, затем переименовываем данные, затем
    # добавляем новые CHECK (UPDATE до снятия ограничения нарушает его).
    op.execute("ALTER TABLE orgs.memberships DROP CONSTRAINT memberships_role_check")
    op.execute("UPDATE orgs.memberships SET role = 'operator' WHERE role = 'admin'")
    op.execute(
        "ALTER TABLE orgs.memberships ADD CONSTRAINT memberships_role_check "
        "CHECK (role IN ('owner', 'operator', 'viewer'))"
    )
    # Приглашения используют те же роли состава (§7).
    op.execute("ALTER TABLE orgs.invites DROP CONSTRAINT invites_role_check")
    op.execute("UPDATE orgs.invites SET role = 'operator' WHERE role = 'admin'")
    op.execute(
        "ALTER TABLE orgs.invites ADD CONSTRAINT invites_role_check "
        "CHECK (role IN ('operator', 'viewer'))"
    )

    # ---------- 5. Идемпотентность заданий отчётов ----------
    op.execute("ALTER TABLE reports.jobs ADD COLUMN params_hash text NOT NULL DEFAULT ''")
    op.execute("UPDATE reports.jobs SET params_hash = md5(kind || '|' || params::text)")
    op.execute(
        """
        CREATE UNIQUE INDEX uq_jobs_active_params ON reports.jobs (org_id, kind, params_hash)
        WHERE status IN ('queued', 'running')
        """
    )

    # ---------- 6. Семейства refresh-сессий ----------
    op.execute("ALTER TABLE auth.sessions ADD COLUMN family_id uuid")
    # Корень цепочки ротации — сама сессия; наследники берут family корня.
    op.execute(
        """
        WITH RECURSIVE chain AS (
            SELECT id, id AS root_id, rotated_from FROM auth.sessions WHERE rotated_from IS NULL
            UNION ALL
            SELECT s.id, c.root_id, s.rotated_from
            FROM auth.sessions s JOIN chain c ON s.rotated_from = c.id
        )
        UPDATE auth.sessions s SET family_id = c.root_id FROM chain c WHERE s.id = c.id
        """
    )
    op.execute("UPDATE auth.sessions SET family_id = id WHERE family_id IS NULL")
    op.execute("ALTER TABLE auth.sessions ALTER COLUMN family_id SET NOT NULL")
    # Новое семейство получает собственный идентификатор по умолчанию;
    # наследники ротации наследуют family корня (задаётся приложением).
    op.execute("ALTER TABLE auth.sessions ALTER COLUMN family_id SET DEFAULT gen_random_uuid()")
    op.execute("CREATE INDEX ON auth.sessions (family_id)")

    # ---------- 7. Счётчик квоты сообщений ----------
    op.execute(
        "ALTER TABLE telemetry.intake_batches ADD COLUMN new_points int NOT NULL DEFAULT 0"
    )
    op.execute("UPDATE telemetry.intake_batches SET new_points = points")
    op.execute("CREATE INDEX ON telemetry.intake_batches (org_id, received_at DESC)")

    # ---------- 8. operator_stats: ссылки на equipment ----------
    op.execute("DROP FUNCTION IF EXISTS telemetry.operator_stats(int)")
    op.execute(
        """
        CREATE FUNCTION telemetry.operator_stats(p_hours int DEFAULT 24)
        RETURNS TABLE (
            org_id uuid, org_name text,
            stations_total bigint, stations_active bigint,
            points_period bigint, points_prev bigint,
            avg_completeness double precision
        )
        LANGUAGE sql SECURITY DEFINER
        SET search_path = telemetry, equipment, orgs, pg_temp
        AS $$
            WITH stat AS (
                SELECT s.id, s.org_id, s.expected_interval_s, s.created_at,
                       COALESCE(s.disabled_at, now()) AS win_to
                FROM equipment.stations s
                WHERE s.deleted_at IS NULL
            ),
            recent AS (
                SELECT p.org_id, pr.station_id, count(*) AS pts
                FROM telemetry.points p
                JOIN equipment.parameters pr ON pr.id = p.parameter_id
                WHERE p.ts > now() - make_interval(hours => p_hours)
                GROUP BY p.org_id, pr.station_id
            ),
            prev AS (
                SELECT p.org_id, pr.station_id, count(*) AS pts
                FROM telemetry.points p
                JOIN equipment.parameters pr ON pr.id = p.parameter_id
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
                            * (SELECT count(*) FROM equipment.parameters pp WHERE pp.station_id = st.id)
                       ) AS expected
                FROM stat st
                LEFT JOIN recent r ON r.station_id = st.id
            )
            SELECT o.id AS org_id, o.name AS org_name,
                   count(ps.sid) AS stations_total,
                   count(ps.sid) FILTER (WHERE ps.pts > 0) AS stations_active,
                   COALESCE(sum(ps.pts), 0) AS points_period,
                   COALESCE((SELECT sum(pv.pts) FROM prev pv
                             JOIN equipment.stations st2 ON st2.id = pv.station_id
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

    # ---------- 9. Роли и гранты ----------
    # platform_app лишается грантов на схемы сервисов: платформенный слой
    # (bootstrap/backup/панель) работает от platform_owner; прикладные роли
    # получают доступ только к своей схеме (A2).
    for schema in ("orgs", "auth", "telemetry", "equipment", "reports"):
        op.execute(f"REVOKE ALL ON SCHEMA {schema} FROM platform_app")
        op.execute(
            f"REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM platform_app"
        )
        op.execute(
            f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {schema} FROM platform_app"
        )
        op.execute(
            f"REVOKE ALL ON ALL FUNCTIONS IN SCHEMA {schema} FROM platform_app"
        )
        for kind in ("TABLES", "SEQUENCES", "FUNCTIONS"):
            op.execute(
                f"ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA {schema} "
                f"REVOKE ALL ON {kind} FROM platform_app"
            )

    # orgs_app: схемы orgs (полный доступ) + auth (сессии, ключи подписи,
    # токены писем — контекст организации, A1: auth слит в orgs).
    op.execute("GRANT USAGE ON SCHEMA orgs, auth TO orgs_app")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA orgs TO orgs_app"
    )
    # аудит организаций — append-only (BASELINE §3)
    op.execute("REVOKE UPDATE, DELETE ON orgs.audit_log FROM orgs_app")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA auth TO orgs_app"
    )
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA orgs, auth TO orgs_app")
    op.execute("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA orgs TO orgs_app")

    # equipment_app: только схема equipment.
    op.execute("GRANT USAGE ON SCHEMA equipment TO equipment_app")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA equipment TO equipment_app"
    )
    op.execute("REVOKE UPDATE, DELETE ON equipment.audit_log FROM equipment_app")
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA equipment TO equipment_app")
    op.execute("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA equipment TO equipment_app")

    # telemetry_app: только схема telemetry.
    op.execute("GRANT USAGE ON SCHEMA telemetry TO telemetry_app")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA telemetry TO telemetry_app"
    )
    op.execute("REVOKE UPDATE, DELETE ON telemetry.audit_log FROM telemetry_app")
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA telemetry TO telemetry_app")
    op.execute("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA telemetry TO telemetry_app")

    # reports_app: только схема reports (строгий RLS на jobs).
    op.execute("GRANT USAGE ON SCHEMA reports TO reports_app")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA reports TO reports_app"
    )
    op.execute("REVOKE UPDATE, DELETE ON reports.audit_log FROM reports_app")
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA reports TO reports_app")
    op.execute("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA reports TO reports_app")

    # reports_worker: пермиссивная политика только на очередь заданий (§3),
    # второй движок воркера с таймаутом 60 с.
    op.execute("DROP POLICY IF EXISTS org_isolation ON reports.jobs")
    op.execute(
        """
        CREATE POLICY org_isolation ON reports.jobs
        FOR ALL TO reports_app
        USING (org_id = orgs.rls_ctx_org())
        WITH CHECK (org_id = orgs.rls_ctx_org())
        """
    )
    op.execute(
        """
        CREATE POLICY worker_queue ON reports.jobs
        FOR ALL TO reports_worker
        USING (true)
        WITH CHECK (true)
        """
    )
    op.execute("GRANT USAGE ON SCHEMA reports TO reports_worker")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON reports.jobs TO reports_worker"
    )
    op.execute("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA reports TO reports_worker")

    # Публичные колонки ключа подписи для проверки JWT всеми сервисами;
    # private_pem доступен только orgs_app (подписывает один сервис — orgs).
    for role in ("equipment_app", "telemetry_app", "reports_app"):
        op.execute(f"GRANT USAGE ON SCHEMA auth TO {role}")
        op.execute(f"GRANT SELECT (kid, public_pem, active) ON auth.keys TO {role}")

    # telemetry читает организации внешних потребителей по X-Api-Key через
    # SECURITY DEFINER-функцию orgs.api_key_org (EXECUTE + USAGE схемы, без
    # доступа к таблицам orgs).
    op.execute("GRANT USAGE ON SCHEMA orgs TO telemetry_app")
    op.execute("GRANT EXECUTE ON FUNCTION orgs.api_key_org(text) TO telemetry_app")

    # Права по умолчанию для будущих таблиц (миграции идут от platform_owner).
    for schema, role in (
        ("orgs", "orgs_app"),
        ("auth", "orgs_app"),
        ("equipment", "equipment_app"),
        ("telemetry", "telemetry_app"),
        ("reports", "reports_app"),
    ):
        op.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA {schema} "
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {role}"
        )
        op.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA {schema} "
            f"GRANT USAGE, SELECT ON SEQUENCES TO {role}"
        )
        op.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE platform_owner IN SCHEMA {schema} "
            f"GRANT EXECUTE ON FUNCTIONS TO {role}"
        )


def downgrade() -> None:
    """Обратный переход: схемы и столбцы возвращаются, новые таблицы удаляются.

    Данные станций/параметров сохраняются (обратный SET SCHEMA); device_keys
    схлопываются обратно в один токен на станцию (последний активный).
    """
    # Восстановление столбца token_hash из активного ключа.
    op.execute("ALTER TABLE equipment.stations ADD COLUMN token_hash text UNIQUE")
    op.execute(
        """
        UPDATE equipment.stations s SET token_hash = k.key_hash
        FROM equipment.device_keys k
        WHERE k.station_id = s.id AND k.status = 'active'
        """
    )
    op.execute("DROP FUNCTION IF EXISTS equipment.find_device_by_key(text)")
    op.execute("DROP TABLE equipment.device_keys")
    op.execute("ALTER TABLE equipment.stations SET SCHEMA telemetry")
    op.execute("ALTER TABLE equipment.parameters SET SCHEMA telemetry")

    op.execute("DROP TABLE IF EXISTS equipment.audit_log, telemetry.audit_log, reports.audit_log")
    op.execute("DROP TABLE IF EXISTS orgs.platform_audit")
    op.execute("DROP INDEX IF EXISTS reports.uq_jobs_active_params")
    op.execute("ALTER TABLE reports.jobs DROP COLUMN IF EXISTS params_hash")
    op.execute("ALTER TABLE auth.sessions DROP COLUMN IF EXISTS family_id")
    op.execute("ALTER TABLE telemetry.intake_batches DROP COLUMN IF EXISTS new_points")
    op.execute("DROP INDEX IF EXISTS telemetry.intake_batches_org_id_received_at_idx")

    op.execute("DROP FUNCTION IF EXISTS telemetry.operator_stats(int)")
    # Восстановление operator_stats в редакции 0003 опущено: функция создана
    # заново при следующем upgrade; для downgrade достаточно её отсутствия
    # перед повторным применением 0005.

    op.execute("UPDATE orgs.memberships SET role = 'admin' WHERE role = 'operator'")
    op.execute("ALTER TABLE orgs.memberships DROP CONSTRAINT memberships_role_check")
    op.execute(
        "ALTER TABLE orgs.memberships ADD CONSTRAINT memberships_role_check "
        "CHECK (role IN ('owner', 'admin', 'viewer'))"
    )
    op.execute("UPDATE orgs.invites SET role = 'admin' WHERE role = 'operator'")
    op.execute("ALTER TABLE orgs.invites DROP CONSTRAINT invites_role_check")
    op.execute(
        "ALTER TABLE orgs.invites ADD CONSTRAINT invites_role_check "
        "CHECK (role IN ('admin', 'viewer'))"
    )
