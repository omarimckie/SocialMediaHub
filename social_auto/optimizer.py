from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from social_auto.timeparse import cell_to_datetime, format_sheet_datetime


def _norm_status(v: Any) -> str:
    return str(v or "").strip().lower()


def _f(v: Any) -> float:
    try:
        if v is None or v == "":
            return 0.0
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _circ_hour_dist(a: int, b: int) -> int:
    d = abs(a - b) % 24
    return min(d, 24 - d)


def _pick_shift(current_hour: int, best_hour: int, max_shift: int) -> int:
    best_h = 0
    best_key: tuple[int, int, int] | None = None
    for h in range(-max_shift, max_shift + 1):
        nh = (current_hour + h) % 24
        d = _circ_hour_dist(nh, best_hour)
        key = (d, abs(h))
        if best_key is None or key < best_key:
            best_key = key
            best_h = h
    return best_h


def best_hour_from_history(rows: list[dict[str, Any]], tz: Any) -> int | None:
    buckets: dict[int, list[float]] = {}
    for r in rows:
        if _norm_status(r.get("status")) != "published":
            continue
        imp = _f(r.get("metric_impressions"))
        eng = _f(r.get("metric_engagements"))
        if imp <= 0 and eng <= 0:
            continue
        st = cell_to_datetime(r.get("scheduled_at"), tz)
        if not st:
            continue
        h = int(st.astimezone(tz).hour)
        score = eng / max(1.0, imp)
        buckets.setdefault(h, []).append(score)
    if not buckets:
        return None
    means = {h: sum(vals) / len(vals) for h, vals in buckets.items()}
    return max(means.items(), key=lambda kv: kv[1])[0]


@dataclass(frozen=True)
class Guard:
    max_shift_hours: int
    min_lead_hours: int
    max_moves_per_week: int


def optimize_draft_times(
    *,
    rows: list[dict[str, Any]],
    tz: Any,
    now: datetime,
    guard: Guard,
    moves_left: int,
) -> tuple[list[dict[str, Any]], int]:
    """
    Returns (updated_rows, moves_consumed).
    Only adjusts rows with status 'draft' (or empty) and empty buffer_update_id.
    """
    best = best_hour_from_history(rows, tz)
    if best is None:
        return rows, 0
    min_lead = now + timedelta(hours=guard.min_lead_hours)
    updated = [dict(r) for r in rows]
    moves = 0
    for r in updated:
        if moves >= moves_left:
            break
        if str(r.get("buffer_update_id") or "").strip():
            continue
        st_raw = _norm_status(r.get("status"))
        if st_raw not in ("", "draft"):
            continue
        st = cell_to_datetime(r.get("scheduled_at"), tz)
        if not st:
            continue
        if st < min_lead:
            continue
        h = int(st.astimezone(tz).hour)
        shift = _pick_shift(h, best, guard.max_shift_hours)
        if shift == 0:
            continue
        new_dt = st + timedelta(hours=shift)
        if new_dt < min_lead:
            new_dt = min_lead
        r["scheduled_at"] = format_sheet_datetime(new_dt.replace(tzinfo=tz))
        moves += 1
    return updated, moves
