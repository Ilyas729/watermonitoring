"""Ядро приёма телеметрии (общее для /internal/data и /api/v1/ingest).

Ревизия 5 (BASELINE §22 п. 31, B2): канал приёма задаётся вызывающим
эндпойнтом и определяет источник точки (§6):

- device   — ключ устройства без пользовательской авторизации (станции,
  имитатор, CI): INSERT ... ON CONFLICT DO UPDATE (идемпотентный upsert,
  повторная отправка обновляет значение и закрепляет точку за каналом);
- sandbox  — ключ устройства + валидный access-JWT оператора организации
  станции (песочница портала): INSERT ... ON CONFLICT DO NOTHING — тестовые
  данные НИКОГДА не перезаписывают данные устройства (§19.7).

Общее для обоих каналов: 401 до резолва при пустом ключе, квота сообщений
(§6, песочница тоже видит 429), запись intake_batches, QC-пометки.
Правила порогов оцениваются ТОЛЬКО в канале device (§19.7: измерение с
источником sandbox не участвует в порогах).

Возвращает (IntakeOut, created): created=True — приняты новые точки
(статус 201 и расход квоты, §6), False — полностью дубликат (200).
"""
from __future__ import annotations

import time
import uuid as uuid_mod
from collections import defaultdict
from datetime import UTC, datetime

from fastapi import Request
from prometheus_client import Counter
from sqlalchemy import text
from sqlalchemy.orm import Session

from common.database import set_rls
from common.errors import ApiError
from common.plans import limits_for, msk_day_start
from services.orgs.security import sha256_hex
from services.telemetry import rules_service
from services.telemetry.schemas import IntakeIn, IntakeOut, RejectedItem

INTAKE_POINTS = Counter(
    "telemetry_intake_points_total", "Принятые точки телеметрии", ["result"]
)
INTAKE_BATCHES = Counter(
    "telemetry_intake_batches_total", "Батчи приёма телеметрии"
)

MAX_BATCH_POINTS = 5000


def norm_batch(payload: IntakeIn) -> list[dict]:
    """Приводит тело к списку измерений {ts, values}."""
    items = []
    if payload.points:
        items = [{"ts": p.ts, "values": p.values} for p in payload.points]
    elif payload.ts is not None and payload.values:
        items = [{"ts": payload.ts, "values": payload.values}]
    if not items:
        raise ApiError(422, "empty_batch", "Пустой батч: нужны поля ts+values или points")
    if len(items) > MAX_BATCH_POINTS:
        raise ApiError(
            422, "batch_too_large", f"Батч не может превышать {MAX_BATCH_POINTS} измерений"
        )
    return items


def _count_existing(session: Session, rows: list[dict]) -> int:
    """Сколько (parameter_id, ts) уже лежит в базе — для квоты новых точек."""
    grouped: dict[str, list] = defaultdict(list)
    for row in rows:
        grouped[str(row["pid"])].append(row["ts"])
    existing = 0
    for pid, ts_list in grouped.items():
        existing += session.execute(
            text(
                "SELECT count(*) FROM telemetry.points "
                "WHERE parameter_id = :pid AND ts = ANY(:tsl)"
            ),
            {"pid": pid, "tsl": ts_list},
        ).scalar_one()
    return existing


def _quota_check(request: Request, session: Session, org_id: str, rows: list[dict]) -> int:
    """Суточная квота сообщений (МСК). Возвращает число новых точек.
    Дубликаты квоту не расходуют (§6). Превышение — 429 с Retry-After."""
    tariff = request.app.state.equipment.tariff(org_id)
    if tariff is None or not rows:
        return 0
    limit = limits_for(tariff).messages_per_day
    day_start = msk_day_start()
    used = session.execute(
        text(
            "SELECT COALESCE(sum(new_points), 0) FROM telemetry.intake_batches "
            "WHERE org_id = :o AND received_at >= :d",
        ),
        {"o": org_id, "d": day_start},
    ).scalar_one() or 0
    existing = _count_existing(session, rows)
    new_points = max(0, len(rows) - existing)
    if used + new_points > limit:
        from datetime import timedelta

        from common.plans import MSK_OFFSET, msk_now

        now_utc = msk_now() - MSK_OFFSET
        tomorrow = (now_utc + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        retry_after = str(max(1, int((tomorrow - now_utc).total_seconds())))
        raise ApiError(
            429, "quota_messages",
            f"Суточная квота сообщений ({limit}) исчерпана",
            details={"limit": limit, "used": int(used)},
            headers={"Retry-After": retry_after},
        )
    return new_points


def run_intake(
    request: Request,
    session: Session,
    payload: IntakeIn,
    device_key: str,
    source: str = "device",
) -> tuple[IntakeOut, bool]:
    """Приём батча от станции. Возвращает (ответ, созданы-новые-точки)."""
    if source not in ("device", "sandbox"):
        raise ApiError(422, "bad_source", "Источник должен быть device или sandbox")
    started = time.perf_counter()
    if not device_key:
        raise ApiError(401, "station_token_required", "Требуется заголовок X-Station-Token")
    station = request.app.state.equipment.resolve(sha256_hex(device_key))
    if station["status"] != "active":
        raise ApiError(409, "station_disabled", "Станция отключена")

    org_id = station["org_id"]
    set_rls(session, **{"app.org_id": org_id})
    params = {p["code"]: p for p in station["params"]}

    rows: list[dict] = []
    rejected: list[RejectedItem] = []
    for item in norm_batch(payload):
        for code, value in item["values"].items():
            param = params.get(code)
            if param is None:
                rejected.append(RejectedItem(ts=item["ts"], code=code, reason="unknown_param"))
                continue
            quality = "g"
            if (param["min_value"] is not None and value < param["min_value"]) or (
                param["max_value"] is not None and value > param["max_value"]
            ):
                quality = "s"
            rows.append(
                {
                    "org": org_id,
                    "pid": param["id"],
                    "code": code,
                    "ts": item["ts"],
                    "v": value,
                    "q": quality,
                }
            )

    new_points = _quota_check(request, session, org_id, rows)
    if not new_points and not rows:
        new_points = 0
    elif not new_points and not request.app.state.equipment.tariff(org_id) and rows:
        # orgs недоступен: квота не проверялась, считаем все принятые новыми.
        new_points = len(rows)

    if rows:
        if source == "sandbox":
            # Песочница: тестовые данные не перезаписывают устройство (§19.7).
            session.execute(
                text(
                    "INSERT INTO telemetry.points (org_id, parameter_id, ts, value, quality, source) "
                    "VALUES (:org, :pid, :ts, :v, :q, 'sandbox') "
                    "ON CONFLICT (parameter_id, ts) DO NOTHING"
                ),
                rows,
            )
        else:
            session.execute(
                text(
                    "INSERT INTO telemetry.points (org_id, parameter_id, ts, value, quality, source) "
                    "VALUES (:org, :pid, :ts, :v, :q, 'device') "
                    "ON CONFLICT (parameter_id, ts) DO UPDATE "
                    "SET value = EXCLUDED.value, quality = EXCLUDED.quality, source = 'device'"
                ),
                rows,
            )

    duration_ms = int((time.perf_counter() - started) * 1000)
    session.execute(
        text(
            "INSERT INTO telemetry.intake_batches "
            "(org_id, station_id, points, upserted, rejected, new_points, duration_ms) "
            "VALUES (:org, :sid, :points, :upserted, :rejected, :new_points, :duration_ms)"
        ),
        {
            "org": org_id,
            "sid": station["station_id"],
            "points": len(rows) + len(rejected),
            "upserted": len(rows),
            "rejected": len(rejected),
            "new_points": new_points,
            "duration_ms": duration_ms,
        },
    )

    # ---------- оценка пороговых правил в той же транзакции (§8) ----------
    # Только канал устройства: измерение с источником sandbox в порогах не
    # участвует (инвариант §19.7). Исторические пакеты (ts старше
    # 2×poll_interval) правилами не оцениваются.
    if rows and source == "device":
        rules_service.evaluate_intake(
            session,
            org_id,
            str(station["station_id"]),
            int(station.get("expected_interval_s") or 60),
            {p["code"]: p.get("unit", "") for p in station["params"]},
            rows,
            now=datetime.now(UTC),
        )
    session.commit()
    INTAKE_POINTS.labels("accepted").inc(len(rows))
    INTAKE_POINTS.labels("rejected").inc(len(rejected))
    INTAKE_BATCHES.inc()
    out = IntakeOut(
        station_id=uuid_mod.UUID(str(station["station_id"])),
        accepted=len(rows),
        rejected=rejected,
        duration_ms=duration_ms,
    )
    return out, bool(new_points)
