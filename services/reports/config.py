"""Настройки сервиса reports."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class ReportsSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    reports_database_url: str = (
        "postgresql+psycopg://reports_app:reports-local@localhost:5432/platform"
    )
    reports_worker_database_url: str = (
        "postgresql+psycopg://reports_worker:reports-worker-local@localhost:5432/platform"
    )
    internal_token: str = "dev-internal-token"
    telemetry_internal_url: str = "http://127.0.0.1:8002"
    equipment_internal_url: str = "http://127.0.0.1:8001"
    orgs_internal_url: str = "http://127.0.0.1:8000"
    storage_dir: str = "var/reports"
    reports_worker_enabled: bool = True
