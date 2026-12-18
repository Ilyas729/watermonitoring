"""Планы тенантов и их квоты — единый источник для всех сервисов (BASELINE §6).

Терминология: «квоты и лимиты ресурсов тенанта», не «тарификация».
Биллинг и приём платежей — вне КП (ТЗ), тарификация отнесена к ВКРМ.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import NamedTuple

MSK_OFFSET = timedelta(hours=3)  # Europe/Moscow, без сезонных переходов


class PlanLimits(NamedTuple):
    stations: int
    users: int
    reports_per_month: int | None  # None — без лимита
    messages_per_day: int
    retention_days: int


PLANS: dict[str, PlanLimits] = {
    "free": PlanLimits(stations=3, users=3, reports_per_month=5,
                       messages_per_day=10_000, retention_days=30),
    "pro": PlanLimits(stations=20, users=10, reports_per_month=None,
                      messages_per_day=200_000, retention_days=90),
}


def limits_for(tariff: str | None) -> PlanLimits:
    return PLANS.get(tariff or "free", PLANS["free"])


def msk_now() -> datetime:
    return datetime.now(UTC) + MSK_OFFSET


def msk_day_start(now: datetime | None = None) -> datetime:
    """Начало календарных суток МСК (границы квот — МСК, BASELINE §6)."""
    moment = (now or msk_now())
    return (moment - MSK_OFFSET).replace(hour=0, minute=0, second=0, microsecond=0)


def msk_month_start(now: datetime | None = None) -> datetime:
    moment = msk_now() if now is None else now
    utc_moment = moment - MSK_OFFSET
    return utc_moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def retention_horizon(tariff: str | None, now: datetime | None = None) -> datetime:
    """Граница «нет данных»: теперь минус ретенция плана (МСК-календарная)."""
    return msk_day_start(now) - timedelta(days=limits_for(tariff).retention_days)
