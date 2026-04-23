from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PublishLogEntry:
    ts_utc: str
    post_id: str
    channel_service: str
    buffer_post_id: str
    live_url: str
    caption_snippet: str


def _log_path(root: Path) -> Path:
    return root / "published_log.csv"


def existing_buffer_ids(root: Path) -> set[str]:
    path = _log_path(root)
    if not path.exists():
        return set()
    with path.open(newline="", encoding="utf-8") as f:
        r = csv.DictReader(f)
        return {row["buffer_post_id"].strip() for row in r if row.get("buffer_post_id")}


def append_entries(root: Path, entries: list[PublishLogEntry]) -> None:
    if not entries:
        return
    path = _log_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        fieldnames = [
            "ts_utc",
            "post_id",
            "channel_service",
            "buffer_post_id",
            "live_url",
            "caption_snippet",
        ]
        w = csv.DictWriter(f, fieldnames=fieldnames)
        if new_file:
            w.writeheader()
        for e in entries:
            w.writerow(
                {
                    "ts_utc": e.ts_utc,
                    "post_id": e.post_id,
                    "channel_service": e.channel_service,
                    "buffer_post_id": e.buffer_post_id,
                    "live_url": e.live_url,
                    "caption_snippet": e.caption_snippet,
                }
            )
