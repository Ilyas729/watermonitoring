"""Внутренние вызовы сервис -> сервис, общие клиенты и отправка писем.

InternalClient несёт три заголовка: X-Internal-Token (секрет сервисов),
X-Org-Id (контекст RLS вызываемого) и X-Request-Id (сквозная трассировка,
A4). Токен и заголовки никогда не логируются.
"""
from __future__ import annotations

import logging
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any

import httpx

from common.errors import ApiError
from common.request_id import with_request_id
from common.settings import BASE_DIR

logger = logging.getLogger("platform.internal")


def require_internal_token(expected: str):
    """Зависимость: проверка заголовка X-Internal-Token (общий секрет сервисов)."""

    def dependency(x_internal_token: str = "") -> None:
        if x_internal_token != expected:
            raise ApiError(401, "bad_internal_token", "Неверный внутренний токен сервиса")

    return dependency


class InternalClient:
    """HTTP-клиент внутреннего API другого сервиса.

    Вызываемый сервис обязан фильтровать данные по X-Org-Id на своей стороне
    (defense in depth, BASELINE §10) — клиент лишь передаёт контекст.
    """

    def __init__(self, base_url: str, internal_token: str, org_id: str, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.internal_token = internal_token
        self.org_id = org_id
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return with_request_id(
            {"X-Internal-Token": self.internal_token, "X-Org-Id": self.org_id}
        )

    def request(self, method: str, path: str, *, params: dict | None = None,
                json: Any | None = None) -> httpx.Response:
        try:
            return httpx.request(
                method,
                f"{self.base_url}{path}",
                params=params,
                json=json,
                headers=self._headers(),
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            raise ApiError(503, "service_unavailable", "Внутренний сервис недоступен") from exc

    def get(self, path: str, params: dict | None = None) -> dict:
        response = self.request("GET", path, params=params)
        self._raise(response)
        return response.json()

    def post(self, path: str, json: Any | None = None, params: dict | None = None) -> dict:
        response = self.request("POST", path, params=params, json=json)
        self._raise(response)
        return response.json()

    @staticmethod
    def _raise(response: httpx.Response) -> None:
        if response.status_code >= 400:
            try:
                error = response.json().get("error", {})
                code = error.get("code", "")
                detail = error.get("message", response.text[:120])
            except ValueError:
                code, detail = "", response.text[:120]
            # 404 внутреннего сервиса — предметная ошибка «не найдено»,
            # её сохраняем (чужие id должны выглядеть как 404, BASELINE §10).
            if response.status_code == 404:
                raise ApiError(404, code or "not_found", detail)
            raise ApiError(502, "internal_service_error", f"Ошибка внутреннего вызова: {detail}")


class OrgsClient:
    """Клиент внутреннего API orgs: тариф организации (для квот/ретенции)."""

    def __init__(self, base_url: str, internal_token: str, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.internal_token = internal_token
        self.timeout = timeout

    def org_brief(self, org_id: str) -> dict | None:
        """{org_id, name, slug, tariff} или None, если организации нет."""
        try:
            response = httpx.get(
                f"{self.base_url}/internal/orgs/{org_id}",
                headers=with_request_id({"X-Internal-Token": self.internal_token}),
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            raise ApiError(503, "orgs_unavailable", "Сервис организаций недоступен") from exc
        if response.status_code != 200:
            return None
        data = response.json()
        return data if data.get("found") else None


class EmailSender:
    """Отправка писем: dir (файлы в var/outbox), console (лог) или smtp (Mailpit)."""

    def __init__(
        self,
        transport: str = "dir",
        sender: str = "ГидроМонитор <no-reply@gidromonitor.local>",
        smtp_host: str = "127.0.0.1",
        smtp_port: int = 1025,
        smtp_user: str = "",
        smtp_password: str = "",
        smtp_tls: bool = False,
        outbox_dir: str | Path | None = None,
    ):
        self.transport = transport
        self.sender = sender
        self.smtp_host = smtp_host
        self.smtp_port = smtp_port
        self.smtp_user = smtp_user
        self.smtp_password = smtp_password
        self.smtp_tls = smtp_tls
        self.outbox = Path(outbox_dir) if outbox_dir else BASE_DIR / "var" / "outbox"

    def send(self, to: str, subject: str, body: str) -> None:
        if self.transport == "smtp":
            import smtplib

            message = MIMEText(body, "plain", "utf-8")
            message["Subject"] = subject
            message["From"] = self.sender
            message["To"] = to
            with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=10) as client:
                if self.smtp_tls:
                    client.starttls()
                if self.smtp_user:
                    client.login(self.smtp_user, self.smtp_password)
                client.send_message(message)
            return
        if self.transport == "dir":
            # Заглушка нативной разработки без Mailpit/SMTP (BASELINE §15):
            # письмо сохраняется файлом .eml в var/outbox — ссылка копируется оттуда.
            import re
            from datetime import datetime

            self.outbox.mkdir(parents=True, exist_ok=True)
            safe_subject = re.sub(r"[^0-9A-Za-zА-Яа-яЁё._-]+", "_", subject)[:48]
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            path = self.outbox / f"{stamp}-{safe_subject}.eml"
            message = MIMEText(body, "plain", "utf-8")
            message["Subject"] = subject
            message["From"] = self.sender
            message["To"] = to
            path.write_bytes(message.as_bytes())
            logger.info("EMAIL -> %s | %s | сохранено: %s", to, subject, path)
            return
        # console: письмо печатается в лог — токены/ссылки копируются оттуда
        logger.info("EMAIL -> %s | %s\n%s\n%s", to, subject, "-" * 48, body)
