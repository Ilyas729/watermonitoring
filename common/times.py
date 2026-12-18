"""Разбор ISO-8601 меток времени из query-параметров (BASELINE §22, п. 27).

'+' в query-строке без %-кодирования доходит до сервера пробелом
(application/x-www-form-urlencoded, RFC 3986), поэтому офсет '+00:00'
превращается в ' 00:00' и datetime.fromisoformat падает. Парсер принимает
все формы: %2B (фреймворк декодирует в '+'), сырой '+' (пришедший пробелом
восстанавливается в '+' перед хвостовым офсетом HH:MM), суффикс 'Z' и
метки без зоны (наивные считаются UTC — как queries.ensure_utc).
"""
from __future__ import annotations

import re
from datetime import UTC, datetime

# Пробел перед хвостовым офсетом HH:MM[:SS] — потерянный '+' query-строки.
# Разделитель даты и времени пробелом ('2026-01-01 00:00') не затрагивается:
# он разбирается fromisoformat напрямую раньше, чем доходит до ремонта.
_LOST_PLUS = re.compile(r" (\d{2}:\d{2}(?::\d{2})?)$")


def parse_iso_ts(value: str) -> datetime:
    """ISO-8601 с зоной; наивные метки считаются UTC.

    Порядок попыток: как есть, форма Z, ремонт потерянного '+' перед
    хвостовым офсетом. ValueError — если ни одна форма не разбирается.
    """
    value = value.strip()
    for candidate in (
        value,
        value.replace("Z", "+00:00").replace("z", "+00:00"),
        _LOST_PLUS.sub(r"+\1", value),
    ):
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    raise ValueError(f"не ISO-8601: {value!r}")
