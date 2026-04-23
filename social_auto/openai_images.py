from __future__ import annotations

import base64
import random
import time
from pathlib import Path

from openai import APIStatusError, OpenAI

from social_auto.retry_http import get_with_retry


def generate_openai_image(
    *,
    api_key: str,
    model: str,
    prompt: str,
    out_path: Path,
) -> Path:
    client = OpenAI(api_key=api_key)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict = {"model": model, "prompt": prompt, "n": 1}
    if str(model).startswith("dall-e"):
        kwargs["size"] = "1024x1024"
    last_gen: BaseException | None = None
    res = None
    for attempt in range(8):
        try:
            res = client.images.generate(**kwargs)
            break
        except APIStatusError as exc:
            last_gen = exc
            if exc.status_code in (429, 503):
                base = min(2.0**attempt, 60.0)
                time.sleep(base + random.uniform(0, 0.35 * base))
                continue
            raise
    if res is None:
        assert last_gen is not None
        raise last_gen
    item = res.data[0]
    if getattr(item, "url", None):
        r = get_with_retry(str(item.url), timeout=120)
        r.raise_for_status()
        out_path.write_bytes(r.content)
    elif getattr(item, "b64_json", None):
        out_path.write_bytes(base64.b64decode(str(item.b64_json)))
    else:
        raise RuntimeError("OpenAI image response missing url and b64_json")
    return out_path
