"""Настройки сервиса equipment."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class EquipmentSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    equipment_database_url: str = (
        "postgresql+psycopg://equipment_app:equipment-local@localhost:5432/platform"
    )
    internal_token: str = "dev-internal-token"
    orgs_internal_url: str = "http://127.0.0.1:8000"
    telemetry_internal_url: str = "http://127.0.0.1:8002"
