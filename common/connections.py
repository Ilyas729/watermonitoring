"""Единый источник бюджета соединений с БД (BASELINE §1, A3).

Каждый сервис подключается собственной ролью с собственным пулом. Суммарный
пик всех пулов обязан укладываться в max_connections PostgreSQL за вычетом
слотов, зарезервированных для суперпользователя. Этот модуль — единственное
место, где задаются размеры пулов и таймауты операторов (app 5 c /
worker 60 с, BASELINE §3/A2); тест test_connections_budget проверяет бюджет.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EngineSpec:
    """Параметры одного движка БД."""

    role: str
    pool_size: int
    max_overflow: int
    statement_timeout_s: int

    @property
    def peak(self) -> int:
        return self.pool_size + self.max_overflow


# PG_DEFAULTS: max_connections по умолчанию для PostgreSQL 16,
# superuser_reserved_connections — резерв для администратора.
PG_MAX_CONNECTIONS = 100
PG_SUPERUSER_RESERVED = 3

ENGINES: dict[str, EngineSpec] = {
    "orgs": EngineSpec("orgs_app", pool_size=5, max_overflow=10, statement_timeout_s=5),
    "equipment": EngineSpec("equipment_app", pool_size=5, max_overflow=10, statement_timeout_s=5),
    "telemetry": EngineSpec("telemetry_app", pool_size=5, max_overflow=10, statement_timeout_s=5),
    "reports": EngineSpec("reports_app", pool_size=5, max_overflow=10, statement_timeout_s=5),
    "reports_worker": EngineSpec("reports_worker", pool_size=2, max_overflow=3, statement_timeout_s=60),
}


def peak_connections() -> int:
    """Суммарный пик всех длинно-живущих пулов платформы."""
    return sum(spec.peak for spec in ENGINES.values())


def budget_limit() -> int:
    """Доступный бюджет: max_connections минус резерв суперпользователя."""
    return PG_MAX_CONNECTIONS - PG_SUPERUSER_RESERVED


def spec_for(name: str) -> EngineSpec:
    if name not in ENGINES:
        raise KeyError(f"Неизвестный движок БД: {name} (доступны: {sorted(ENGINES)})")
    return ENGINES[name]
