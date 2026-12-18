"""Pydantic-схемы сервиса equipment (станции, параметры, ключи устройств)."""
from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class ParameterIn(BaseModel):
    code: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    unit: str = Field(min_length=1, max_length=20)
    min_value: float | None = None
    max_value: float | None = None


class RuleIn(BaseModel):
    """Пороговое правило из мастера станции (предзаполнено профилем §9)."""

    param_code: str = Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")
    op: str = Field(pattern="^(between|lte|gte)$")
    value_low: float | None = None
    value_high: float | None = None
    duration_sec: int = Field(default=180, ge=0, le=86400)
    hysteresis_pct: float = Field(default=5.0, ge=0, le=50)
    close_delay_sec: int = Field(default=120, ge=0, le=86400)
    enabled: bool = True


class StationCreateIn(BaseModel):
    code: str = Field(min_length=2, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=2, max_length=120)
    expected_interval_s: int = Field(default=60, ge=5, le=86400)
    params: list[ParameterIn] = Field(min_length=1, max_length=10)
    normative_profile: str | None = Field(default=None, max_length=40)
    rules: list[RuleIn] = Field(default_factory=list, max_length=10)


class StationUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    expected_interval_s: int | None = Field(default=None, ge=5, le=86400)
    status: str | None = Field(default=None, pattern="^(active|disabled)$")


class ParameterOut(BaseModel):
    code: str
    unit: str
    min_value: float | None
    max_value: float | None


class StationOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    status: str
    expected_interval_s: int
    created_at: datetime
    disabled_at: datetime | None
    params: list[ParameterOut] = []
    normative_profile: str | None = None
    rules_applied: bool = True


class StationSecretOut(StationOut):
    device_key: str = Field(description="Ключ устройства — показывается только один раз")


class StationListItemOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    status: str
    expected_interval_s: int
    created_at: datetime


class DeviceKeyOut(BaseModel):
    id: uuid.UUID
    key_prefix: str
    status: str
    created_at: datetime
    grace_until: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None


class DeviceKeySecretOut(DeviceKeyOut):
    device_key: str = Field(description="Новый ключ устройства — показывается один раз")
