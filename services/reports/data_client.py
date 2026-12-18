"""Внутренние клиенты данных: станции — equipment, ряды — telemetry, тариф — orgs."""
from __future__ import annotations

from common.internal import InternalClient, OrgsClient


class TelemetryClient:
    """reports -> telemetry (внутренний API, X-Internal-Token + X-Org-Id)."""

    def __init__(self, base_url: str, internal_token: str, org_id: str):
        self.base_url = base_url.rstrip("/")
        self.internal_token = internal_token
        self.org_id = org_id

    def _client(self) -> InternalClient:
        return InternalClient(self.base_url, self.internal_token, self.org_id)

    def series(
        self,
        station_id: str,
        t_from: str,
        t_to: str,
        codes: list[str] | None = None,
        max_points: int = 2000,
        include_sandbox: bool = False,
    ) -> dict:
        params = {
            "station_id": station_id,
            "t_from": t_from,
            "t_to": t_to,
            "max_points": max_points,
            "include_sandbox": str(include_sandbox).lower(),
        }
        if codes:
            params["codes"] = ",".join(codes)
        return self._client().get("/internal/series", params)

    def gaps(self, station_id: str, t_from: str, t_to: str, include_sandbox: bool = False) -> dict:
        return self._client().get(
            "/internal/gaps",
            {"station_id": station_id, "t_from": t_from, "t_to": t_to,
             "include_sandbox": str(include_sandbox).lower()},
        )

    def completeness(self, station_id: str, t_from: str, t_to: str, include_sandbox: bool = False) -> dict:
        return self._client().get(
            "/internal/completeness",
            {"station_id": station_id, "t_from": t_from, "t_to": t_to,
             "include_sandbox": str(include_sandbox).lower()},
        )

    def rules(self, station_id: str) -> list[dict]:
        """Правила станции — линии норматива на графиках PDF (§11)."""
        return self._client().get(
            "/internal/rules", {"station_id": station_id}
        ).get("items", [])

    def events(self, station_id: str, t_from: str, t_to: str) -> list[dict]:
        """События-эпизоды за окно — лист «Превышения» XLSX и axvspan PDF (§11)."""
        return self._client().get(
            "/internal/events",
            {"station_id": station_id, "t_from": t_from, "t_to": t_to},
        ).get("items", [])

    def qc_counters(self, station_id: str, t_from: str, t_to: str, include_sandbox: bool = False) -> list[dict]:
        """QC-счётчики: валидные и вне физического диапазона (§8)."""
        return self._client().get(
            "/internal/qc-counters",
            {"station_id": station_id, "t_from": t_from, "t_to": t_to,
             "include_sandbox": str(include_sandbox).lower()},
        ).get("items", [])

    def corrections(self, station_id: str, t_from: str, t_to: str) -> list[dict]:
        """Коррекции значений за окно — столбец «Статус» XLSX (B4, §11).

        Запись аудита value.correct хранит естественный ключ точки
        (station/param/ts) в payload; фильтрация по окну — на стороне telemetry."""
        return self._client().get(
            "/internal/corrections",
            {"station_id": station_id, "t_from": t_from, "t_to": t_to},
        ).get("items", [])


class EquipmentDataClient:
    """reports -> equipment: список станций и карточка (X-Org-Id, RLS)."""

    def __init__(self, base_url: str, internal_token: str, org_id: str):
        self.base_url = base_url.rstrip("/")
        self.internal_token = internal_token
        self.org_id = org_id

    def _client(self) -> InternalClient:
        return InternalClient(self.base_url, self.internal_token, self.org_id)

    def station(self, station_id: str) -> dict:
        return self._client().get(f"/internal/stations/{station_id}")

    def stations(self) -> list[dict]:
        return self._client().get("/internal/stations").get("items", [])


def org_brief(orgs_url: str, internal_token: str, org_id: str) -> dict:
    """Тариф и название организации (internal API orgs)."""
    brief = OrgsClient(orgs_url, internal_token).org_brief(org_id)
    return brief or {"name": "?", "tariff": "?"}
