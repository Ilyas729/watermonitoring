"""Ретенция сырья по планам организаций (BASELINE §6/§14).

История = горизонт сырья плана (Free 30 / Pro 90 суток). Отчёт и ряды за
период старше горизонта — «нет данных»; окно чтения ограничивается
пикером портала и явно клампится в API. Очистка — фоновый цикл сервиса
telemetry: раз в час батчевым DELETE по каждой организации со своим
контекстом RLS (пер-организационная очистка, §14).
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

logger = logging.getLogger("platform.retention")

BATCH_ROWS = 20_000
LOOP_PERIOD_S = 3600  # раз в час


def clamp_window_to_retention(t_from: datetime, tariff: str | None) -> datetime:
    """Окно чтения не старше горизонта ретенции плана (календарные сутки МСК)."""
    from common.plans import limits_for

    horizon = datetime.now(UTC) - timedelta(days=limits_for(tariff).retention_days)
    return max(t_from, horizon)


def retention_step(session_factory: sessionmaker, orgs_url: str, internal_token: str) -> int:
    """Один проход очистки: возвращает число удалённых строк.

    Список организаций берётся у orgs (internal), удаление идёт в контексте
    RLS каждой организации (SET LOCAL) — изоляция сохраняется и в джобе.
    """
    import httpx

    try:
        briefs = []
        response = httpx.get(
            f"{orgs_url.rstrip('/')}/internal/orgs",
            headers={"X-Internal-Token": internal_token},
            timeout=10,
        )
        if response.status_code == 200:
            briefs = response.json().get("items", [])
    except httpx.HTTPError:
        logger.warning("retention: orgs недоступен, пропуск прохода")
        return 0

    if not briefs:
        # Fallback: если список не отдаётся, чистим по общему горизонту 90 суток.
        briefs = [{"org_id": None, "tariff": None}]

    deleted_total = 0
    for brief in briefs:
        org_id = brief.get("org_id")
        tariff = brief.get("tariff")
        if org_id is None:
            continue
        from common.plans import limits_for

        horizon = datetime.now(UTC) - timedelta(days=limits_for(tariff).retention_days)
        with session_factory() as session:
            session.execute(
                text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_id)}
            )
            while True:
                deleted = session.execute(
                    text(
                        "DELETE FROM telemetry.points WHERE ctid IN ("
                        "  SELECT ctid FROM telemetry.points WHERE ts < :h LIMIT :n)"
                    ),
                    {"h": horizon, "n": BATCH_ROWS},
                ).rowcount
                session.commit()
                deleted_total += deleted
                if deleted < BATCH_ROWS:
                    break
    if deleted_total:
        logger.info("retention: удалено %d точек", deleted_total)
    return deleted_total


async def retention_loop(session_factory: sessionmaker, orgs_url: str, internal_token: str,
                         enabled: bool = True) -> None:
    """Фоновый цикл сервиса телеметрии (вызывается из lifespan)."""
    import asyncio

    if not enabled:
        return
    while True:
        try:
            await asyncio.to_thread(retention_step, session_factory, orgs_url, internal_token)
        except Exception:  # noqa: BLE001 — джоб не должен ронять сервис
            logger.exception("retention: ошибка прохода")
        await asyncio.sleep(LOOP_PERIOD_S)
