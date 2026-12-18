"""Фабрика приложения сервиса телеметрии (порт 8002)."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from common.auth import make_db_key_provider
from common.database import make_engine, make_session_factory
from common.errors import install_error_handlers
from common.metrics import MetricsMiddleware, metrics_response
from common.request_id import RequestIdMiddleware, configure_logging
from common.settings import load_env


def build_app() -> FastAPI:
    load_env()
    from services.telemetry.config import TelemetrySettings
    from services.telemetry.equipment_client import EquipmentClient
    from services.telemetry.retention import retention_loop
    from services.telemetry.routers import ingest, internal, operator, public, rules

    configure_logging()
    settings = TelemetrySettings()
    engine = make_engine(settings.telemetry_database_url, budget_name="telemetry")
    session_factory = make_session_factory(engine)
    key_provider = make_db_key_provider(session_factory)
    equipment = EquipmentClient(settings.equipment_internal_url, settings.internal_token)
    equipment.set_orgs_url(settings.orgs_internal_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        retention_task = asyncio.create_task(
            retention_loop(
                session_factory,
                settings.orgs_internal_url,
                settings.internal_token,
                enabled=settings.retention_enabled,
            )
        )
        yield
        retention_task.cancel()
        engine.dispose()

    app = FastAPI(title="ГидроМонитор · Телеметрия", version="1.0.0", lifespan=lifespan)
    install_error_handlers(app)
    app.add_middleware(MetricsMiddleware, service="telemetry")
    app.add_middleware(RequestIdMiddleware)

    @app.get("/health", tags=["Служебные"])
    def health() -> dict:
        """Liveness-проба (без проверки БД — BASELINE §11)."""
        return {"service": "telemetry", "status": "ok"}

    @app.get("/ready", tags=["Служебные"])
    def ready() -> dict:
        with session_factory() as session:
            session.execute(text("SELECT 1"))
        return {"service": "telemetry", "status": "ready"}

    @app.get("/metrics", tags=["Служебные"])
    def metrics():
        return metrics_response()

    app.include_router(public.router)
    app.include_router(rules.router)
    app.include_router(operator.router)
    app.include_router(internal.router, include_in_schema=False)  # внутренние — наружу не публикуются (§10)
    app.include_router(ingest.router)  # /api/v1/ingest — публичный приём (§8, B2)

    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.key_provider = key_provider
    app.state.equipment = equipment
    return app


app = build_app()
