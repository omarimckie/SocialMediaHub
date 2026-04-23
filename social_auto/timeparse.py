from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from dateutil import parser as dateparser


def cell_to_datetime(value: Any, tz: timezone) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        dt = dateparser.parse(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(tz)
    if isinstance(value, (int, float)):
        base = datetime(1899, 12, 30, tzinfo=tz)
        return base + timedelta(days=float(value))
    return None


def to_buffer_utc_iso(local_dt: datetime) -> str:
    utc = local_dt.astimezone(timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def format_sheet_datetime(local_dt: datetime) -> str:
    return local_dt.strftime("%Y-%m-%d %H:%M:%S")
