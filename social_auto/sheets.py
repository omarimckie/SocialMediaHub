from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build


SCOPES = ("https://www.googleapis.com/auth/spreadsheets",)

# Headers that may be absent on older Posts tabs; read_table treats them as empty.
OPTIONAL_HEADER_COLUMNS = frozenset({"caption_provider"})

REQUIRED_COLUMNS = [
    "post_id",
    "scheduled_at",
    "caption",
    "media_mode",
    "media_path",
    "openai_prompt",
    "template_id",
    "post_to_instagram",
    "post_to_facebook",
    "post_to_pinterest",
    "status",
    "buffer_update_id",
    "metric_impressions",
    "metric_engagements",
    "metric_clicks",
    "metric_saves",
    "metric_period",
    "website_url",
    "post_shape",
    "buffer_publish_mode",
    "caption_provider",
]


@dataclass
class SheetTable:
    headers: list[str]
    rows: list[dict[str, Any]]  # includes _row: int (1-based)

    def by_post_id(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in self.rows:
            pid = str(r.get("post_id") or "").strip()
            if pid:
                out[pid] = r
        return out


def _col_letter(n: int) -> str:
    if n < 1:
        raise ValueError("column index must be >= 1")
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _a1_range(tab: str, ncols: int, nrows: int = 2000) -> str:
    return f"'{tab}'!A1:{_col_letter(ncols)}{nrows}"


def read_table(*, sheet_id: str, service_account_file: Path, tab: str) -> SheetTable:
    creds = Credentials.from_service_account_file(str(service_account_file), scopes=SCOPES)
    svc = build("sheets", "v4", credentials=creds, cache_discovery=False)
    rng = _a1_range(tab, len(REQUIRED_COLUMNS))
    res = svc.spreadsheets().values().get(spreadsheetId=sheet_id, range=rng).execute()
    values = res.get("values") or []
    if not values:
        raise RuntimeError("Sheet appears empty; expected a header row.")
    headers = [str(c or "").strip() for c in values[0]]
    idx = {h: i for i, h in enumerate(headers) if h}
    missing = [c for c in REQUIRED_COLUMNS if c not in idx and c not in OPTIONAL_HEADER_COLUMNS]
    if missing:
        raise RuntimeError(f"Sheet header row missing columns: {missing}. Found: {headers}")
    body_rows: list[dict[str, Any]] = []
    for r_i, row in enumerate(values[1:], start=2):
        d: dict[str, Any] = {"_row": r_i}
        for col in REQUIRED_COLUMNS:
            if col not in idx:
                d[col] = ""
                continue
            i = idx[col]
            d[col] = row[i] if i < len(row) else ""
        body_rows.append(d)
    return SheetTable(headers=headers, rows=body_rows)


def update_row(
    *,
    sheet_id: str,
    service_account_file: Path,
    tab: str,
    row_index: int,
    row_dict: dict[str, Any],
) -> None:
    creds = Credentials.from_service_account_file(str(service_account_file), scopes=SCOPES)
    svc = build("sheets", "v4", credentials=creds, cache_discovery=False)
    last = _col_letter(len(REQUIRED_COLUMNS))
    rng = f"'{tab}'!A{row_index}:{last}{row_index}"
    ordered = [row_dict.get(c, "") for c in REQUIRED_COLUMNS]
    svc.spreadsheets().values().update(
        spreadsheetId=sheet_id,
        range=rng,
        valueInputOption="USER_ENTERED",
        body={"values": [ordered]},
    ).execute()


def append_rows(
    *,
    sheet_id: str,
    service_account_file: Path,
    tab: str,
    rows: list[list[Any]],
) -> None:
    if not rows:
        return
    creds = Credentials.from_service_account_file(str(service_account_file), scopes=SCOPES)
    svc = build("sheets", "v4", credentials=creds, cache_discovery=False)
    last = _col_letter(len(REQUIRED_COLUMNS))
    rng = f"'{tab}'!A:{last}"
    svc.spreadsheets().values().append(
        spreadsheetId=sheet_id,
        range=rng,
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body={"values": rows},
    ).execute()
