"""0001: схема orgs — организации, пользователи, членства, приглашения, API-ключи, аудит, RLS.

Первая миграция цепочки. Создаёт схему orgs с полной изоляцией арендаторов
на уровне строк (RLS) и функции SECURITY DEFINER для сквозных операций
(регистрация, приём приглашения, lookup'ы для сервиса auth).

Revision ID: 0001
Revises:
Create Date: 2026-12-17
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA = "orgs"


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")

    # ---------- Хелпер контекста RLS ----------
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.rls_ctx_org() RETURNS uuid
        LANGUAGE sql STABLE
        AS $$ SELECT NULLIF(current_setting('app.org_id', true), '')::uuid $$;
        """
    )

    # ---------- Таблицы ----------
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.organizations (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            name        text NOT NULL,
            slug        text NOT NULL UNIQUE,
            tariff      text NOT NULL DEFAULT 'free' CHECK (tariff IN ('free', 'pro')),
            settings    jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            created_at  timestamptz NOT NULL DEFAULT now(),
            deleted_at  timestamptz
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.users (
            id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            email             text NOT NULL UNIQUE,
            password_hash     text NOT NULL,
            name              text NOT NULL,
            is_operator       boolean NOT NULL DEFAULT false,
            email_verified_at timestamptz,
            created_at        timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    # Пользователь — глобальная сущность идентификации, не принадлежит
    # организации, поэтому RLS на orgs.users сознательно не включается
    # (доступ инкапсулирован функциями ниже и кодом сервисов).
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.memberships (
            id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id     uuid NOT NULL REFERENCES {SCHEMA}.organizations(id) ON DELETE CASCADE,
            user_id    uuid NOT NULL REFERENCES {SCHEMA}.users(id) ON DELETE CASCADE,
            role       text NOT NULL DEFAULT 'viewer' CHECK (role IN ('owner', 'admin', 'viewer')),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (org_id, user_id)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.invites (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id      uuid NOT NULL REFERENCES {SCHEMA}.organizations(id) ON DELETE CASCADE,
            email       text NOT NULL,
            role        text NOT NULL DEFAULT 'viewer' CHECK (role IN ('admin', 'viewer')),
            token_hash  text NOT NULL UNIQUE,
            invited_by  uuid REFERENCES {SCHEMA}.users(id),
            created_at  timestamptz NOT NULL DEFAULT now(),
            expires_at  timestamptz NOT NULL DEFAULT (now() + interval '7 days'),
            accepted_at timestamptz
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.api_keys (
            id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id       uuid NOT NULL REFERENCES {SCHEMA}.organizations(id) ON DELETE CASCADE,
            name         text NOT NULL,
            key_prefix   text NOT NULL,
            key_hash     text NOT NULL UNIQUE,
            created_at   timestamptz NOT NULL DEFAULT now(),
            last_used_at timestamptz,
            revoked_at   timestamptz
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.audit_log (
            id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            org_id     uuid NOT NULL REFERENCES {SCHEMA}.organizations(id) ON DELETE CASCADE,
            user_id    uuid,
            action     text NOT NULL,
            entity     text NOT NULL,
            entity_id  text,
            payload    jsonb NOT NULL DEFAULT '{{}}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(f"CREATE INDEX ON {SCHEMA}.audit_log (org_id, created_at DESC)")

    # ---------- RLS ----------
    for table, column in (
        ("organizations", "id"),
        ("memberships", "org_id"),
        ("invites", "org_id"),
        ("api_keys", "org_id"),
        ("audit_log", "org_id"),
    ):
        op.execute(f"ALTER TABLE {SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY org_isolation ON {SCHEMA}.{table}
            FOR ALL
            USING ({column} = {SCHEMA}.rls_ctx_org())
            WITH CHECK ({column} = {SCHEMA}.rls_ctx_org())
            """
        )

    # ---------- Функции SECURITY DEFINER ----------
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.register_org(
            p_org_name text, p_slug text, p_email text,
            p_password_hash text, p_user_name text, p_tariff text DEFAULT 'free'
        ) RETURNS TABLE (v_org_id uuid, v_user_id uuid)
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = {SCHEMA}, pg_temp
        AS $$
        DECLARE
            v_org  uuid;
            v_user uuid;
        BEGIN
            IF EXISTS (SELECT 1 FROM {SCHEMA}.users WHERE lower(email) = lower(p_email)) THEN
                RAISE EXCEPTION 'email_taken';
            END IF;
            IF EXISTS (SELECT 1 FROM {SCHEMA}.organizations WHERE slug = p_slug) THEN
                RAISE EXCEPTION 'slug_taken';
            END IF;

            INSERT INTO {SCHEMA}.organizations (name, slug, tariff)
                VALUES (p_org_name, p_slug, p_tariff) RETURNING id INTO v_org;
            INSERT INTO {SCHEMA}.users (email, password_hash, name)
                VALUES (lower(p_email), p_password_hash, p_user_name) RETURNING id INTO v_user;
            INSERT INTO {SCHEMA}.memberships (org_id, user_id, role)
                VALUES (v_org, v_user, 'owner');

            -- Приглашения, ожидающие этот адрес, применяются автоматически.
            INSERT INTO {SCHEMA}.memberships (org_id, user_id, role)
            SELECT i.org_id, v_user, i.role
            FROM {SCHEMA}.invites i
            WHERE lower(i.email) = lower(p_email)
              AND i.accepted_at IS NULL AND i.expires_at > now()
            ON CONFLICT (org_id, user_id) DO NOTHING;

            UPDATE {SCHEMA}.invites i
            SET accepted_at = now()
            WHERE lower(i.email) = lower(p_email)
              AND i.accepted_at IS NULL AND i.expires_at > now();

            RETURN QUERY SELECT v_org, v_user;
        END;
        $$;
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.memberships_for_user(p_user uuid)
        RETURNS TABLE (org_id uuid, org_name text, slug text, tariff text, role text, created_at timestamptz)
        LANGUAGE sql SECURITY DEFINER
        SET search_path = {SCHEMA}, pg_temp
        AS $$
            SELECT o.id, o.name, o.slug, o.tariff, m.role, m.created_at
            FROM {SCHEMA}.memberships m
            JOIN {SCHEMA}.organizations o ON o.id = m.org_id
            WHERE m.user_id = p_user AND o.deleted_at IS NULL
            ORDER BY m.created_at;
        $$;
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.accept_invite(p_token_hash text, p_user uuid)
        RETURNS TABLE (v_org_id uuid, v_role text)
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = {SCHEMA}, pg_temp
        AS $$
        DECLARE
            v_org uuid; v_role text; v_exp timestamptz; v_acc timestamptz;
        BEGIN
            SELECT i.org_id, i.role, i.expires_at, i.accepted_at
            INTO v_org, v_role, v_exp, v_acc
            FROM {SCHEMA}.invites i WHERE i.token_hash = p_token_hash;

            IF v_org IS NULL THEN
                RAISE EXCEPTION 'invite_not_found';
            END IF;
            IF v_acc IS NOT NULL THEN
                RAISE EXCEPTION 'invite_used';
            END IF;
            IF v_exp < now() THEN
                RAISE EXCEPTION 'invite_expired';
            END IF;

            INSERT INTO {SCHEMA}.memberships (org_id, user_id, role)
            VALUES (v_org, p_user, v_role)
            ON CONFLICT (org_id, user_id) DO UPDATE SET role = EXCLUDED.role;

            UPDATE {SCHEMA}.invites SET accepted_at = now() WHERE token_hash = p_token_hash;
            RETURN QUERY SELECT v_org, v_role;
        END;
        $$;
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.user_by_email(p_email text)
        RETURNS TABLE (id uuid, email text, password_hash text, name text,
                       is_operator boolean, email_verified_at timestamptz)
        LANGUAGE sql SECURITY DEFINER
        SET search_path = {SCHEMA}, pg_temp
        AS $$
            SELECT u.id, u.email, u.password_hash, u.name, u.is_operator, u.email_verified_at
            FROM {SCHEMA}.users u WHERE lower(u.email) = lower(p_email);
        $$;
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.user_by_id(p_user uuid)
        RETURNS TABLE (id uuid, email text, password_hash text, name text,
                       is_operator boolean, email_verified_at timestamptz)
        LANGUAGE sql SECURITY DEFINER
        SET search_path = {SCHEMA}, pg_temp
        AS $$
            SELECT u.id, u.email, u.password_hash, u.name, u.is_operator, u.email_verified_at
            FROM {SCHEMA}.users u WHERE u.id = p_user;
        $$;
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.api_key_org(p_key_hash text)
        RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = {SCHEMA}, pg_temp
        AS $$
        DECLARE v_org uuid;
        BEGIN
            SELECT k.org_id INTO v_org
            FROM {SCHEMA}.api_keys k
            WHERE k.key_hash = p_key_hash AND k.revoked_at IS NULL;
            IF v_org IS NOT NULL THEN
                UPDATE {SCHEMA}.api_keys SET last_used_at = now() WHERE key_hash = p_key_hash;
            END IF;
            RETURN v_org;
        END;
        $$;
        """
    )

    op.execute(
        f"""
        CREATE FUNCTION {SCHEMA}.org_brief(p_org uuid)
        RETURNS TABLE (org_id uuid, name text, slug text, tariff text)
        LANGUAGE sql SECURITY DEFINER
        SET search_path = {SCHEMA}, pg_temp
        AS $$
            SELECT o.id, o.name, o.slug, o.tariff
            FROM {SCHEMA}.organizations o
            WHERE o.id = p_org AND o.deleted_at IS NULL;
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
