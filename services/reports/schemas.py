"""Pydantic-схемы сервиса отчётов."""
from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field

KINDS = (
    "pdf_station_daily",
    "pdf_station_period",
    "pdf_org_summary",
    "pdf_gaps",
    "xlsx_series",
)


class JobCreateIn(BaseModel):
    kind: str
    params: dict = Field(default_factory=dict)


class JobOut(BaseModel):
    id: uuid.UUID
    kind: str
    params: dict
    status: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    file_name: str | None = None
    file_size: int | None = None
    error: str | None = None
    duration_ms: int | None = None


class StationDailyParams(BaseModel):
    station_id: uuid.UUID
    date: date


class StationPeriodParams(BaseModel):
    station_id: uuid.UUID
    t_from: datetime
    t_to: datetime


class OrgSummaryParams(BaseModel):
    t_from: datetime
    t_to: datetime


class GapsParams(BaseModel):
    station_id: uuid.UUID
    t_from: datetime
    t_to: datetime


class XlsxSeriesParams(BaseModel):
    station_id: uuid.UUID
    codes: list[str] = Field(default_factory=list, max_length=10)
    t_from: datetime
    t_to: datetime
    max_points: int = Field(default=2000, ge=10, le=2000)
    # Флаг включения точек песочницы в данные отчёта (BASELINE §6/§16,
    # ревизия 5/B2: по умолчанию песочница исключена — §19.7).
    include_sandbox: bool = False


def validate_params(kind: str, params: dict) -> dict:
    """Валидация параметров задания по типу отчёта."""
    models = {
        "pdf_station_daily": StationDailyParams,
        "pdf_station_period": StationPeriodParams,
        "pdf_org_summary": OrgSummaryParams,
        "pdf_gaps": GapsParams,
        "xlsx_series": XlsxSeriesParams,
    }
    if kind not in models:
        raise ValueError(f"Неизвестный тип отчёта: {kind}")
    validated = models[kind](**params)
    result = validated.model_dump(mode="json")
    if "t_from" in result and "t_to" in result and result["t_from"] >= result["t_to"]:
        raise ValueError("Окно: from должно быть меньше to")
    return result
