"""Движки БД, фабрики сессий и установка контекста RLS.

Размеры пулов и таймауты операторов задаются в common.connections —
единственном источнике бюджета соединений (A3): app 5 c / worker 60 с,
бюджет всех пулов ≤ max_connections − резерв суперпользователя.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from common.connections import spec_for


def make_engine(url: str, budget_name: str | None = None) -> Engine:
    """Движок с параметрами из бюджета соединений (budget_name — ключ ENGINES).

    statement_timeout задаётся на уровне подключения (SET через options),
    поэтому долгий оператор обязан быть на воркерском движке (60 с),
    а прикладные запросы снимаются по 5 с (BASELINE §10).
    """
    spec = spec_for(budget_name) if budget_name else None
    if spec is None:
        # Движки вне бюджета (разовые утилиты: миграции, бенчмарк, backup)
        return create_engine(url, pool_pre_ping=True)
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=spec.pool_size,
        max_overflow=spec.max_overflow,
        connect_args={"options": f"-c statement_timeout={spec.statement_timeout_s * 1000}"},
    )


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def set_rls(session: Session, **settings: Any) -> None:
    """Устанавливает транзакционно-локальные GUC для политик RLS.

    Вызывается в начале транзакции (autobegin) до первого обращения к
    защищённым таблицам. is_local=true сбрасывает значения при
    commit/rollback — контекст арендатора не протекает через пул.
    """
    for key, value in settings.items():
        session.execute(
            text("SELECT set_config(:key, :value, true)"),
            {"key": key, "value": str(value)},
        )
