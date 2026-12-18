"""Pydantic-схемы сервиса телеметрии (приём и чтение данных)."""
from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class MeasurementIn(BaseModel):
    ts: datetime
    values: dict[str, float] = Field(min_length=1)


class IntakeIn(BaseModel):
    """Одно измерение или батч (поле points) — оба варианта валидны."""

    ts: datetime | None = None
    values: dict[str, float] | None = None
    points: list[MeasurementIn] | None = None


class RejectedItem(BaseModel):
    ts: datetime | None
    code: str
    reason: str


class IntakeOut(BaseModel):
    station_id: uuid.UUID
    accepted: int
    rejected: list[RejectedItem]
    duration_ms: int


class SeriesPointOut(BaseModel):
    ts: datetime
    v: float
    min: float | None = None
    max: float | None = None
    n: int | None = None


class SeriesItemOut(BaseModel):
    code: str
    unit: str
    bucket_s: int
    raw_points: int
    points: list[SeriesPointOut]


class SeriesOut(BaseModel):
    station_id: uuid.UUID
    from_: datetime = Field(validation_alias="from", serialization_alias="from")
    to: datetime
    series: list[SeriesItemOut]

    model_config = {"populate_by_name": True}


class GapOut(BaseModel):
    from_: datetime = Field(validation_alias="from", serialization_alias="from")
    to: datetime
    duration_s: float
    missing_est: int

    model_config = {"populate_by_name": True}


class GapsItemOut(BaseModel):
    code: str
    unit: str
    expected_interval_s: int
    gaps: list[GapOut]


class GapsOut(BaseModel):
    station_id: uuid.UUID
    items: list[GapsItemOut]


class CompletenessItemOut(BaseModel):
    code: str
    unit: str
    expected: int
    received: int
    completeness: float | None
    degenerate_full: bool = Field(
        default=False, description="Полное наполнение при нулевом ожидании (BASELINE §16)"
    )


class CompletenessOut(BaseModel):
    station_id: uuid.UUID
    window_from: datetime
    window_to: datetime
    active_window: dict
    items: list[CompletenessItemOut]


class SummaryOut(BaseModel):
    stations_total: int
    stations_active_24h: int
    points_24h: int
    points_prev_24h: int
    avg_completeness_24h: float
    open_events: int = Field(default=0, description="Открытые события (§5)")
    last_point_at: datetime | None


# ---------- Правила и события (BASELINE §8/§9) ----------


class RuleCreateIn(BaseModel):
    param_code: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    op: str = Field(pattern="^(between|lte|gte)$")
    value_low: float | None = None
    value_high: float | None = None
    duration_sec: int = Field(default=180, ge=0, le=86400)
    hysteresis_pct: float = Field(default=5.0, ge=0, le=50)
    close_delay_sec: int = Field(default=120, ge=0, le=86400)
    enabled: bool = True

    def checked(self) -> "RuleCreateIn":
        if self.op == "between" and (self.value_low is None or self.value_high is None):
            raise ValueError("op=between требует value_low и value_high")
        if self.op == "lte" and self.value_high is None:
            raise ValueError("op=lte требует value_high")
        if self.op == "gte" and self.value_low is None:
            raise ValueError("op=gte требует value_low")
        return self


class RuleUpdateIn(BaseModel):
    op: str | None = Field(default=None, pattern="^(between|lte|gte)$")
    value_low: float | None = None
    value_high: float | None = None
    duration_sec: int | None = Field(default=None, ge=0, le=86400)
    hysteresis_pct: float | None = Field(default=None, ge=0, le=50)
    close_delay_sec: int | None = Field(default=None, ge=0, le=86400)
    enabled: bool | None = None


class RuleOut(BaseModel):
    id: uuid.UUID
    station_id: uuid.UUID
    param_code: str
    op: str
    value_low: float | None
    value_high: float | None
    duration_sec: int
    hysteresis_pct: float
    close_delay_sec: int
    enabled: bool
    created_at: datetime
    updated_at: datetime


class AckIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class CloseIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class EventOut(BaseModel):
    id: uuid.UUID
    station_id: uuid.UUID
    rule_id: uuid.UUID | None = None  # SET NULL при удалении правила — снимок живёт
    param_code: str
    unit: str
    op: str
    side: str
    norm_low: float | None
    norm_high: float | None
    opened_at: datetime
    closed_at: datetime | None
    close_reason: str | None
    extremum_min: float | None
    extremum_max: float | None
    exceed_seconds: float
    last_ts: datetime | None
    last_value: float | None
    ack_by: uuid.UUID | None
    ack_at: datetime | None
    ack_note: str | None


class CorrectionIn(BaseModel):
    """Коррекция принятого значения по естественному ключу (§8).

    Меняются value и/или quality; ts, station_id, param_code и source
    неизменяемы. Причина обязательна; события не переоцениваются.
    """

    station_id: uuid.UUID
    ts: datetime
    param_code: str = Field(min_length=1, max_length=40)
    value: float | None = None
    quality: str | None = Field(default=None, pattern="^(g|s)$")
    reason: str = Field(min_length=3, max_length=500)


class CorrectionOut(BaseModel):
    station_id: uuid.UUID
    param_code: str
    ts: datetime
    value: float
    quality: str
    corrected: bool = True


class NormativeValueOut(BaseModel):
    param_code: str
    unit: str
    op: str
    value_low: float | None
    value_high: float | None
    source: str
    status: str
    note: str


class NormativeProfileOut(BaseModel):
    code: str
    name: str
    description: str
    values: list[NormativeValueOut] = []
