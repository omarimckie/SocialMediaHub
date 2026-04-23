from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass
class OptimizerState:
    iso_week_key: str
    moves_used: int

    @staticmethod
    def week_key(now: datetime) -> str:
        y, w, _ = now.isocalendar()
        return f"{y}-W{w:02d}"

    @classmethod
    def load(cls, path: Path, now: datetime) -> "OptimizerState":
        key = cls.week_key(now)
        if not path.exists():
            return cls(iso_week_key=key, moves_used=0)
        raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("iso_week_key") != key:
            return cls(iso_week_key=key, moves_used=0)
        return cls(iso_week_key=key, moves_used=int(raw.get("moves_used", 0)))

    def save(self, path: Path) -> None:
        path.write_text(
            json.dumps({"iso_week_key": self.iso_week_key, "moves_used": self.moves_used}, indent=2),
            encoding="utf-8",
        )


def can_move(state: OptimizerState, max_moves: int) -> bool:
    return state.moves_used < max_moves


def record_move(state: OptimizerState) -> None:
    state.moves_used += 1
