"""Фабрика приложения сервиса отчётов с фоновым воркером на отдельной роли."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from common.auth import make_db_key_provider
from common.database import make_engine, make_session_factory
from common.errors import install_error_handlers
from common.metrics import MetricsMiddleware, metrics_response
from common.request_id import RequestIdMiddleware, configure_logging
from common.settings import BASE_DIR, load_env


def build_app() -> FastAPI:
    load_env()
    from services.reports.config import ReportsSettings
    from services.reports.routers import internal as internal_router
    from services.reports.routers import reports as reports_router
    from services.reports.worker import Worker

    configure_logging()
    settings = ReportsSettings()
    # Два движка: API — reports_app (строгий RLS, таймаут 5 с), воркер —
    # reports_worker (пермиссивная политика на jobs, таймаут 60 с) — A2.
    engine = make_engine(settings.reports_database_url, budget_name="reports")
    worker_engine = make_engine(
        settings.reports_worker_database_url, budget_name="reports_worker"
    )
    session_factory = make_session_factory(engine)
    worker_session_factory = make_session_factory(worker_engine)
    key_provider = make_db_key_provider(session_factory)
    storage = (
        Path(settings.storage_dir)
        if Path(settings.storage_dir).is_absolute()
        else BASE_DIR / settings.storage_dir
    )
    storage.mkdir(parents=True, exist_ok=True)
    worker = Worker(settings, session_factory, worker_session_factory)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        task = None
        if settings.reports_worker_enabled:
            async def loop():
                import logging

                logger = logging.getLogger("platform.reports.worker")
                while True:
                    try:
                        had_job = await run_in_threadpool(worker.step)
                    except Exception:  # noqa: BLE001 — сбой шага не роняет воркер
                        logger.exception("worker.step: ошибка, продолжаю")
                        had_job = True
                    if not had_job:
                        await asyncio.sleep(1)

            task = asyncio.create_task(loop())
        yield
        if task:
            task.cancel()
        engine.dispose()
        worker_engine.dispose()

    app = FastAPI(title="ГидроМонитор · Отчёты", version="1.0.0", lifespan=lifespan)
    install_error_handlers(app)
    app.add_middleware(MetricsMiddleware, service="reports")
    app.add_middleware(RequestIdMiddleware)

    @app.get("/health", tags=["Служебные"])
    def health() -> dict:
        """Liveness-проба (без проверки БД — BASELINE §11)."""
        return {"service": "reports", "status": "ok"}

    @app.get("/ready", tags=["Служебные"])
    def ready() -> dict:
        with session_factory() as session:
            session.execute(text("SELECT 1"))
        return {"service": "reports", "status": "ready"}

    @app.get("/metrics", tags=["Служебные"])
    def metrics():
        return metrics_response()

    app.include_router(reports_router.router)
    app.include_router(internal_router.router, include_in_schema=False)  # внутренние — наружу не публикуются (§10)

    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.key_provider = key_provider
    app.state.storage = storage
    app.state.worker = worker
    return app


app = build_app()
