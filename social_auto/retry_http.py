from __future__ import annotations

import random
import time
from typing import Any

import requests


def _backoff_seconds(resp: requests.Response | None, attempt: int) -> float:
    if resp is not None:
        ra = resp.headers.get("Retry-After")
        if ra:
            try:
                return min(float(ra), 120.0)
            except ValueError:
                pass
    base = min(2.0**attempt, 60.0)
    return base + random.uniform(0, 0.35 * base)


def post_json_with_retry(
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, Any],
    timeout: int = 120,
    max_attempts: int = 8,
    max_sleep_seconds: float = 120.0,
    log_label: str = "",
) -> requests.Response:
    last: requests.Response | None = None
    label = log_label or url
    for attempt in range(max_attempts):
        resp = requests.post(url, headers=headers, json=json_body, timeout=timeout)
        last = resp
        if resp.status_code in (429, 503):
            wait = min(_backoff_seconds(resp, attempt), max_sleep_seconds)
            print(
                f"[rate-limit] {label} HTTP {resp.status_code}; sleeping {wait:.1f}s "
                f"(attempt {attempt + 1}/{max_attempts})",
                flush=True,
            )
            time.sleep(wait)
            continue
        return resp
    assert last is not None
    if last.status_code in (429, 503):
        raise RuntimeError(
            f"{label} still returned HTTP {last.status_code} after {max_attempts} attempts; "
            "wait several minutes, widen spacing, or set buffer_push_services in config.yaml "
            "(fewer networks per row)."
        )
    return last


def get_with_retry(
    url: str,
    *,
    timeout: int = 120,
    max_attempts: int = 8,
    log_label: str = "GET",
) -> requests.Response:
    last: requests.Response | None = None
    for attempt in range(max_attempts):
        resp = requests.get(url, timeout=timeout)
        last = resp
        if resp.status_code in (429, 503):
            wait = _backoff_seconds(resp, attempt)
            print(
                f"[rate-limit] {log_label} HTTP {resp.status_code}; sleeping {wait:.1f}s "
                f"(attempt {attempt + 1}/{max_attempts})",
                flush=True,
            )
            time.sleep(wait)
            continue
        return resp
    assert last is not None
    if last.status_code in (429, 503):
        raise RuntimeError(
            f"{log_label} still returned HTTP {last.status_code} after {max_attempts} attempts."
        )
    return last
