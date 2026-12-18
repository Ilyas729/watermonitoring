"""Фабрика приложения сервиса оборудования (equipment) — порт 8001 (A1)."""
from __future__ import annotations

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
    from services.equipment.config import EquipmentSettings
    from services.equipment.routers import internal, stations

    configure_logging()
    settings = EquipmentSettings()
    engine = make_engine(settings.equipment_database_url, budget_name="equipment")
    session_factory = make_session_factory(engine)
    key_provider = make_db_key_provider(session_factory)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        engine.dispose()

    app = FastAPI(title="ГидроМонитор · Оборудование", version="1.0.0", lifespan=lifespan)
    install_error_handlers(app)
    app.add_middleware(MetricsMiddleware, service="equipment")
    app.add_middleware(RequestIdMiddleware)

    @app.get("/health", tags=["Служебные"])
    def health() -> dict:
        """Liveness-проба (без проверки БД — BASELINE §11)."""
        return {"service": "equipment", "status": "ok"}

    @app.get("/ready", tags=["Служебные"])
    def ready() -> dict:
        with session_factory() as session:
            session.execute(text("SELECT 1"))
        return {"service": "equipment", "status": "ready"}

    @app.get("/metrics", tags=["Служебные"])
    def metrics():
        return metrics_response()

    app.include_router(stations.router)
    app.include_router(internal.router, include_in_schema=False)  # внутренние — наружу не публикуются (§10)

    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.key_provider = key_provider
    return app


app = build_app()
