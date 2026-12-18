"""Настройки сервиса telemetry."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class TelemetrySettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    telemetry_database_url: str = (
        "postgresql+psycopg://telemetry_app:telemetry-local@localhost:5432/platform"
    )
    internal_token: str = "dev-internal-token"
    equipment_internal_url: str = "http://127.0.0.1:8001"
    orgs_internal_url: str = "http://127.0.0.1:8000"
    retention_enabled: bool = True
