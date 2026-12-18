"""Юнит-тесты общего парсера ISO-8601 из query-параметров (§22, п. 27).

'+' в query-строке без %-кодирования доходит пробелом — парсер
восстанавливает офсет; разделитель даты и времени пробелом не ломается.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from common.times import parse_iso_ts

pytestmark = pytest.mark.common


def test_1_offset_forms_are_equal() -> None:
    """%2B, сырой '+' (пришёл пробелом) и Z дают один момент времени."""
    expected = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    assert parse_iso_ts("2026-12-18T10:00:00+00:00") == expected  # %2B после декодирования
    assert parse_iso_ts("2026-12-18T10:00:00 00:00") == expected  # сырой '+' стал пробелом
    assert parse_iso_ts("2026-12-18T10:00:00Z") == expected
    assert parse_iso_ts("2026-12-18T10:00:00z") == expected  # нижний регистр


def test_2_non_utc_offsets_repaired() -> None:
    """Офсет МСК и офсет с секундами восстанавливаются так же."""
    msk = timezone(timedelta(hours=3))
    assert parse_iso_ts("2026-12-18T13:00:00 03:00") == datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    assert parse_iso_ts("2026-12-18T10:00:00 03:00").utcoffset() == msk.utcoffset(None)
    assert parse_iso_ts("2026-12-18T10:00:00.500 00:00") == datetime(
        2026, 12, 18, 10, 0, 0, 500000, tzinfo=UTC
    )


def test_3_space_separator_and_naive_are_utc() -> None:
    """Разделитель даты/времени пробелом не превращается в '+';
    наивные метки считаются UTC (как queries.ensure_utc)."""
    assert parse_iso_ts("2026-12-18 10:00:00") == datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    assert parse_iso_ts("2026-12-18 10:00") == datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
    assert parse_iso_ts("2026-12-18").tzinfo is UTC
    # пробел-разделитель + потерянный '+' одновременно
    assert parse_iso_ts("2026-12-18 10:00:00 00:00") == datetime(2026, 12, 18, 10, 0, tzinfo=UTC)


def test_4_invalid_raises() -> None:
    for bad in ("", "not-a-date", "2026-13-01T00:00:00+00:00", "2026-12-18T10:00:00 25:00"):
        with pytest.raises(ValueError):
            parse_iso_ts(bad)
