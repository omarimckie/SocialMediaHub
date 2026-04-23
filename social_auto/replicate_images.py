from __future__ import annotations

import base64
import random
import time
from pathlib import Path
from typing import Any

from replicate.client import Client
from replicate.exceptions import ModelError, ReplicateError

from social_auto.retry_http import get_with_retry


def _first_image_ref(output: Any) -> str:
    """Resolve model output to an https URL or a data: URI (Replicate SDK may wrap URLs in ``FileOutput``)."""
    if isinstance(output, str) and output.startswith(("http://", "https://", "data:")):
        return output
    url = getattr(output, "url", None)
    if isinstance(url, str) and url.startswith(("http://", "https://", "data:")):
        return url
    if isinstance(output, (list, tuple)) and output:
        return _first_image_ref(output[0])
    raise RuntimeError(f"Unexpected Replicate output (expected image URL or FileOutput): {output!r}")


def _write_image_from_ref(ref: str, out_path: Path) -> None:
    if ref.startswith("data:"):
        if "," not in ref:
            raise RuntimeError(f"Malformed data URL from Replicate: {ref[:120]!r}…")
        _, b64 = ref.split(",", 1)
        out_path.write_bytes(base64.b64decode(b64))
        return
    r = get_with_retry(ref, timeout=180, max_attempts=6)
    r.raise_for_status()
    out_path.write_bytes(r.content)


def generate_replicate_image(
    *,
    api_token: str,
    model: str,
    prompt: str,
    out_path: Path,
    reference_paths: list[Path],
    replicate_input: dict[str, Any],
) -> Path:
    """
    Run a Replicate image model (default: FLUX.2 family with optional reference uploads).
    ``replicate_input`` should not include ``prompt`` or ``input_images``; those are set here.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    client = Client(api_token=api_token)

    inp = dict(replicate_input)
    inp["prompt"] = prompt

    if reference_paths:
        urls: list[str] = []
        for p in reference_paths:
            uploaded = client.files.create(str(p))
            u = uploaded.urls.get("get")
            if not u:
                vals = [v for v in uploaded.urls.values() if isinstance(v, str) and v.startswith("http")]
                u = vals[0] if vals else ""
            if u:
                urls.append(u)
        if urls:
            inp["input_images"] = urls

    last_err: BaseException | None = None
    for attempt in range(8):
        try:
            output = client.run(model, input=inp)
            ref = _first_image_ref(output)
            _write_image_from_ref(ref, out_path)
            return out_path
        except ModelError as exc:
            err = getattr(exc.prediction, "error", None) or str(exc)
            raise RuntimeError(
                f"Replicate model error ({model}): {err}. "
                f"If this mentions unknown input fields, check `image_generation.replicate_input` "
                f"against the model's API (FLUX.2 flex uses `steps`, not `num_inference_steps`)."
            ) from exc
        except ReplicateError as exc:
            last_err = exc
            st = getattr(exc, "status", None)
            msg = str(exc).lower()
            if st in (429, 503) or "429" in msg or "503" in msg or "throttle" in msg or "rate" in msg:
                base = min(2.0**attempt, 60.0)
                time.sleep(base + random.uniform(0, 0.35 * base))
                continue
            raise
        except OSError as exc:
            last_err = exc
            msg = str(exc).lower()
            if "429" in msg or "503" in msg:
                base = min(2.0**attempt, 60.0)
                time.sleep(base + random.uniform(0, 0.35 * base))
                continue
            raise
    assert last_err is not None
    if isinstance(last_err, ReplicateError):
        raise RuntimeError(
            f"Replicate API still failing after retries for {model!r} (often 429/503). {last_err}"
        ) from last_err
    raise last_err
