"""Клиент внутреннего API equipment: резолв ключей и метаданные станций.

Кэш резолва (BASELINE §10): положительный 15 с, отрицательный 2 с — окно
вступления отзыва/ротации ключа в силу ≤ 15 с (BASELINE §7). Тариф
организации для квот кэшируется на 60 с.
"""
from __future__ import annotations

import time

import httpx

from common.errors import ApiError
from common.internal import InternalClient, OrgsClient
from common.request_id import with_request_id

RESOLVE_POSITIVE_TTL = 15.0
RESOLVE_NEGATIVE_TTL = 2.0
TARIFF_TTL = 60.0


class EquipmentClient:
    def __init__(self, base_url: str, internal_token: str, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.internal_token = internal_token
        self.timeout = timeout
        self._resolve_cache: dict[str, tuple[dict | None, float]] = {}
        self._tariff_cache: dict[str, tuple[str | None, float]] = {}
        self._orgs_base_url: str | None = None

    def set_orgs_url(self, url: str) -> None:
        self._orgs_base_url = url

    # ---------- резолв ключа устройства ----------

    def resolve(self, key_hash: str) -> dict:
        """Хэш ключа -> данные станции (кэш: +15 с / −2 с)."""
        now = time.monotonic()
        hit = self._resolve_cache.get(key_hash)
        if hit and now - hit[1] < (RESOLVE_POSITIVE_TTL if hit[0] else RESOLVE_NEGATIVE_TTL):
            if hit[0] is None:
                raise ApiError(401, "bad_station_token", "Недействительный ключ станции")
            return hit[0]
        try:
            response = httpx.post(
                f"{self.base_url}/internal/keys/resolve",
                json={"key_hash": key_hash},
                headers=with_request_id({"X-Internal-Token": self.internal_token}),
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            # equipment недоступен: 503, не 401 (BASELINE §10).
            if hit and hit[0]:
                return hit[0]  # в пределах окна — работаем по кэшу
            raise ApiError(503, "equipment_unavailable", "Сервис оборудования недоступен") from exc
        if response.status_code == 404:
            self._resolve_cache[key_hash] = (None, now)
            raise ApiError(401, "bad_station_token", "Недействительный ключ станции")
        if response.status_code == 403:
            data = response.json().get("error", {})
            raise ApiError(409, "station_disabled", data.get("message", "Станция отключена"))
        if response.status_code >= 400:
            raise ApiError(502, "equipment_error", "Ошибка резолва ключа")
        data = response.json()
        self._resolve_cache[key_hash] = (data, now)
        return data

    # ---------- метаданные станций (X-Org-Id, RLS на стороне equipment) ----------

    def station(self, station_id: str, org_id: str) -> dict:
        return InternalClient(
            self.base_url, self.internal_token, org_id, timeout=self.timeout
        ).get(f"/internal/stations/{station_id}")

    def stations(self, org_id: str) -> list[dict]:
        data = InternalClient(
            self.base_url, self.internal_token, org_id, timeout=self.timeout
        ).get("/internal/stations")
        return data.get("items", [])

    # ---------- тариф организации (квоты/ретенция) ----------

    def tariff(self, org_id: str) -> str | None:
        now = time.monotonic()
        hit = self._tariff_cache.get(org_id)
        if hit and now - hit[1] < TARIFF_TTL:
            return hit[0]
        if not self._orgs_base_url:
            return None
        try:
            brief = OrgsClient(self._orgs_base_url, self.internal_token).org_brief(org_id)
        except ApiError:
            brief = None
        tariff = brief.get("tariff") if brief else None
        self._tariff_cache[org_id] = (tariff, now)
        return tariff
