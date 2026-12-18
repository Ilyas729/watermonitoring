"""0006: доменное ядро §8/§9 — нормативы, правила, события, состояние правил.

Ревизия 3 (журнал BASELINE §22, п. 28): инвентарь ревизии показал, что
§8/§9 не были реализованы, а диапазон параметра (min/max) подменял
норматив — pH в сиде имел «физический» диапазон 6–9, т.е. сам норматив
СанПиН. Противоречие: §8 требует различать физический диапазон датчика
(out_of_range, QC, исключается из агрегатов и порогов) и норматив
(превышение внутри диапазона — валидное значение, обязано давать событие;
инвариант §19.7). Здесь вводятся:

1. telemetry.normative_profiles / normative_values — справочник профилей
   (без RLS, глобальный каталог; питьевой профиль заполняется здесь же).
2. telemetry.threshold_rules — пороговые правила станции (RLS): один
   параметр — одно правило, направления between/lte/gte, duration_sec /
   hysteresis_pct / close_delay_sec (BASELINE §8).
3. telemetry.threshold_events — события-эпизоды (RLS): opened_at/
   closed_at/close_reason, экстремумы, квитирование ack_by/ack_at/ack_note.
4. telemetry.rule_state — состояние правила между пачками приёма (RLS):
   непрерывность и накопление длительности переживают границы пачки и
   рестарт процесса приёма (состояние в БД, не в памяти).
5. equipment.stations.normative_profile — выбранный профиль (код), а также
   rules_applied/pending_rules — флаг и буфер bulk-применения правил при
   создании станции (контракт §10.3: при отказе станция остаётся с флагом
   «правила не применены» и кнопкой повтора; распределённая транзакция
   не вводится).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-18
"""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

SCHEMA = "telemetry"


def upgrade() -> None:
    # ---------- 1. Справочник нормативных профилей (§9) ----------
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.normative_profiles (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            code        text NOT NULL UNIQUE,
            name        text NOT NULL,
            description text NOT NULL DEFAULT '',
            created_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.normative_values (
            id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            profile_id uuid NOT NULL REFERENCES {SCHEMA}.normative_profiles(id) ON DELETE CASCADE,
            param_code text NOT NULL,
            unit       text NOT NULL,
            op         text NOT NULL CHECK (op IN ('between', 'lte', 'gte')),
            value_low  double precision,
            value_high double precision,
            source     text NOT NULL DEFAULT '',
            status     text NOT NULL CHECK (status IN ('normative', 'expert')),
            note       text NOT NULL DEFAULT '',
            UNIQUE (profile_id, param_code),
            CHECK (
                (op = 'between' AND value_low IS NOT NULL AND value_high IS NOT NULL)
                OR (op = 'lte' AND value_high IS NOT NULL)
                OR (op = 'gte' AND value_low IS NOT NULL)
            )
        )
        """
    )
    # Справочник глобальный (не тенантный) — RLS не требуется; чтение —
    # публичный GET /api/v1/data/normatives (BASELINE §9).

    # Питьевой профиль: pH 6–9 и мутность ≤ 2,6 ЕМФ — СанПиН 1.2.3685-21
    # (нормативы); O₂ ≥ 6,0 — экспертный порог с пометкой «не норматив»;
    # EC и расход — экспертные значения (правятся под объект).
    op.execute(
        f"""
        INSERT INTO {SCHEMA}.normative_profiles (code, name, description)
        VALUES ('drinking', 'Питьевая вода',
                'Пороги хозяйственно-питьевого назначения. pH и мутность — '
                'СанПиН 1.2.3685-21; растворённый кислород, электропроводность '
                'и расход — экспертные пороги, не нормативы.')
        ON CONFLICT (code) DO NOTHING
        """
    )
    op.execute(
        f"""
        INSERT INTO {SCHEMA}.normative_values
            (profile_id, param_code, unit, op, value_low, value_high, source, status, note)
        SELECT p.id, v.param_code, v.unit, v.op, v.value_low, v.value_high,
               v.source, v.status, v.note
        FROM {SCHEMA}.normative_profiles p
        CROSS JOIN (VALUES
            ('ph',   'ед. pH',   'between', 6.0::double precision, 9.0::double precision,
             'СанПиН 1.2.3685-21', 'normative', ''),
            ('turb', 'ЕМФ',      'lte',     NULL::double precision, 2.6::double precision,
             'СанПиН 1.2.3685-21 (по формазину)', 'normative', ''),
            ('do',   'мг/дм³',   'gte',     6.0::double precision, NULL::double precision,
             'экспертный порог', 'expert', 'не норматив — экспертное значение'),
            ('ec',   'мкСм/см',  'between', 200.0::double precision, 1000.0::double precision,
             'экспертный порог', 'expert', 'не норматив — правьте под объект'),
            ('flow', 'м³/ч',     'between', 0.0::double precision, 1000.0::double precision,
             'экспертный порог', 'expert', 'не норматив — правьте под объект')
        ) AS v(param_code, unit, op, value_low, value_high, source, status, note)
        WHERE p.code = 'drinking'
        ON CONFLICT (profile_id, param_code) DO NOTHING
        """
    )

    # ---------- 2. Пороговые правила (§8) ----------
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.threshold_rules (
            id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id          uuid NOT NULL REFERENCES orgs.organizations(id) ON DELETE CASCADE,
            station_id      uuid NOT NULL REFERENCES equipment.stations(id) ON DELETE CASCADE,
            param_code      text NOT NULL,
            op              text NOT NULL CHECK (op IN ('between', 'lte', 'gte')),
            value_low       double precision,
            value_high      double precision,
            duration_sec    int NOT NULL DEFAULT 180 CHECK (duration_sec BETWEEN 0 AND 86400),
            hysteresis_pct  double precision NOT NULL DEFAULT 5.0
                            CHECK (hysteresis_pct BETWEEN 0 AND 50),
            close_delay_sec int NOT NULL DEFAULT 120 CHECK (close_delay_sec BETWEEN 0 AND 86400),
            enabled         boolean NOT NULL DEFAULT true,
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now(),
            UNIQUE (station_id, param_code),
            CHECK (
                (op = 'between' AND value_low IS NOT NULL AND value_high IS NOT NULL)
                OR (op = 'lte' AND value_high IS NOT NULL)
                OR (op = 'gte' AND value_low IS NOT NULL)
            )
        )
        """
    )

    # ---------- 3. События-эпизоды (§8) ----------
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.threshold_events (
            id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id         uuid NOT NULL REFERENCES orgs.organizations(id) ON DELETE CASCADE,
            station_id     uuid NOT NULL REFERENCES equipment.stations(id) ON DELETE CASCADE,
            rule_id        uuid REFERENCES {SCHEMA}.threshold_rules(id) ON DELETE SET NULL,
            param_code     text NOT NULL,
            unit           text NOT NULL DEFAULT '',
            op             text NOT NULL,
            side           text NOT NULL CHECK (side IN ('above', 'below')),
            norm_low       double precision,
            norm_high      double precision,
            opened_at      timestamptz NOT NULL,
            closed_at      timestamptz,
            close_reason   text,
            closed_by      uuid,
            extremum_min   double precision,
            extremum_max   double precision,
            exceed_seconds double precision NOT NULL DEFAULT 0,
            last_ts        timestamptz,
            last_value     double precision,
            ack_by         uuid,
            ack_at         timestamptz,
            ack_note       text
        )
        """
    )
    op.execute(f"CREATE INDEX ON {SCHEMA}.threshold_events (org_id, opened_at DESC)")
    op.execute(f"CREATE INDEX ON {SCHEMA}.threshold_events (station_id, opened_at DESC)")
    op.execute(
        f"CREATE INDEX open_events_by_org ON {SCHEMA}.threshold_events (org_id, opened_at DESC) "
        "WHERE closed_at IS NULL"
    )

    # ---------- 4. Состояние правил между пачками (§8) ----------
    op.execute(
        f"""
        CREATE TABLE {SCHEMA}.rule_state (
            rule_id            uuid PRIMARY KEY REFERENCES {SCHEMA}.threshold_rules(id) ON DELETE CASCADE,
            org_id             uuid NOT NULL REFERENCES orgs.organizations(id) ON DELETE CASCADE,
            station_id         uuid NOT NULL,
            param_code         text NOT NULL,
            in_episode         boolean NOT NULL DEFAULT false,
            event_id           uuid REFERENCES {SCHEMA}.threshold_events(id) ON DELETE SET NULL,
            run_started_at     timestamptz,
            exceed_seconds     double precision NOT NULL DEFAULT 0,
            extremum_min       double precision,
            extremum_max       double precision,
            pending_close_since timestamptz,
            last_ts            timestamptz,
            last_value         double precision,
            updated_at         timestamptz NOT NULL DEFAULT now()
        )
        """
    )

    # ---------- 5. RLS ----------
    for table in ("threshold_rules", "threshold_events", "rule_state"):
        op.execute(f"ALTER TABLE {SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY org_isolation ON {SCHEMA}.{table}
            FOR ALL
            USING (org_id = orgs.rls_ctx_org())
            WITH CHECK (org_id = orgs.rls_ctx_org())
            """
        )

    # ---------- 6. Станция: профиль нормативов и bulk-правила (§9, §10.3) ----------
    op.execute("ALTER TABLE equipment.stations ADD COLUMN normative_profile text")
    op.execute(
        "ALTER TABLE equipment.stations ADD COLUMN rules_applied boolean NOT NULL DEFAULT false"
    )
    op.execute(
        "ALTER TABLE equipment.stations ADD COLUMN pending_rules jsonb"
    )

    # Гранты: таблицы созданы platform_owner в своих схемах — действуют
    # ALTER DEFAULT PRIVILEGES из 0005 (telemetry_app / equipment_app).


def downgrade() -> None:
    op.execute("ALTER TABLE equipment.stations DROP COLUMN IF EXISTS pending_rules")
    op.execute("ALTER TABLE equipment.stations DROP COLUMN IF EXISTS rules_applied")
    op.execute("ALTER TABLE equipment.stations DROP COLUMN IF EXISTS normative_profile")
    op.execute(f"DROP TABLE IF EXISTS {SCHEMA}.rule_state CASCADE")
    op.execute(f"DROP TABLE IF EXISTS {SCHEMA}.threshold_events CASCADE")
    op.execute(f"DROP TABLE IF EXISTS {SCHEMA}.threshold_rules CASCADE")
    op.execute(f"DROP TABLE IF EXISTS {SCHEMA}.normative_values CASCADE")
    op.execute(f"DROP TABLE IF EXISTS {SCHEMA}.normative_profiles CASCADE")
