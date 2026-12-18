"""Настройки сервиса orgs (переменные окружения, см. .env.example)."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class OrgsSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    orgs_database_url: str = "postgresql+psycopg://orgs_app:orgs-local@localhost:5432/platform"
    internal_token: str = "dev-internal-token"
    equipment_internal_url: str = "http://127.0.0.1:8001"
    telemetry_internal_url: str = "http://127.0.0.1:8002"
    reports_internal_url: str = "http://127.0.0.1:8003"
    email_transport: str = "dir"
    email_from: str = "ГидроМонитор <no-reply@gidromonitor.local>"
    smtp_host: str = "127.0.0.1"
    smtp_port: int = 1025
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_tls: bool = False
    portal_base_url: str = "http://localhost:5173"
    access_token_ttl_min: int = 15
    refresh_token_ttl_days: int = 30
