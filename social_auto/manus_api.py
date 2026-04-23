from __future__ import annotations

import random
import time
from typing import Any

import requests


def _headers(api_key: str) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "x-manus-api-key": api_key,
    }


def _request_with_retry(
    *,
    method: str,
    url: str,
    api_key: str,
    timeout: int = 60,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    last_err: BaseException | None = None
    for attempt in range(6):
        try:
            r = requests.request(
                method,
                url,
                headers=_headers(api_key),
                json=json_body,
                params=params,
                timeout=timeout,
            )
            if r.status_code in (429, 503):
                base = min(2.0**attempt, 45.0)
                time.sleep(base + random.uniform(0, 0.35 * base))
                continue
            r.raise_for_status()
            data: dict[str, Any] = r.json()
            if not bool(data.get("ok", False)):
                err = data.get("error") or {}
                code = str(err.get("code") or "")
                msg = str(err.get("message") or "Manus API error")
                if code == "rate_limited":
                    base = min(2.0**attempt, 45.0)
                    time.sleep(base + random.uniform(0, 0.35 * base))
                    continue
                raise RuntimeError(f"Manus API error ({code}): {msg}")
            return data
        except (requests.RequestException, ValueError) as exc:
            last_err = exc
            msg = str(exc).lower()
            if "429" in msg or "503" in msg or "rate" in msg:
                base = min(2.0**attempt, 45.0)
                time.sleep(base + random.uniform(0, 0.35 * base))
                continue
            if attempt < 2:
                time.sleep(0.6 + random.random())
                continue
            raise
    assert last_err is not None
    raise RuntimeError(f"Manus API request failed after retries: {last_err}") from last_err


def create_task(
    *,
    api_key: str,
    message_content: str | list[dict[str, Any]],
    agent_profile: str = "manus-1.6",
    locale: str = "en",
) -> str:
    data = _request_with_retry(
        method="POST",
        url="https://api.manus.ai/v2/task.create",
        api_key=api_key,
        json_body={
            "message": {"content": message_content},
            "interactive_mode": False,
            "hide_in_task_list": True,
            "agent_profile": agent_profile,
            "locale": locale,
        },
    )
    task_id = str(data.get("task_id") or "").strip()
    if not task_id:
        raise RuntimeError(f"Manus task.create returned no task_id: {data}")
    return task_id


def wait_for_text_result(
    *,
    api_key: str,
    task_id: str,
    timeout_seconds: int = 180,
) -> str:
    deadline = time.time() + max(20, timeout_seconds)
    last_status = ""
    while time.time() < deadline:
        data = _request_with_retry(
            method="GET",
            url="https://api.manus.ai/v2/task.listMessages",
            api_key=api_key,
            params={"task_id": task_id, "order": "asc", "limit": 200},
        )
        msgs = data.get("messages") or []
        latest_text = ""
        for m in msgs:
            typ = str(m.get("type") or "")
            if typ == "assistant_message":
                am = m.get("assistant_message") or {}
                c = str(am.get("content") or "").strip()
                if c:
                    latest_text = c
            elif typ == "status_update":
                su = m.get("status_update") or {}
                st = str(su.get("agent_status") or "").strip().lower()
                if st:
                    last_status = st
        if last_status == "error":
            raise RuntimeError(f"Manus task error for {task_id}")
        if last_status == "waiting":
            raise RuntimeError(
                f"Manus task {task_id} is waiting for user input/confirmation; interactive_mode must stay false."
            )
        if last_status == "stopped" and latest_text:
            return latest_text
        time.sleep(2.5)
    raise TimeoutError(f"Timed out waiting for Manus task {task_id} (last_status={last_status or 'unknown'})")

