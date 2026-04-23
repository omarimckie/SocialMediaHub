from __future__ import annotations

import random
import time
from io import BytesIO
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types
from google.genai.errors import APIError

_MAX_GEMINI_REF_IMAGES = 6
_GEMINI_INLINE_BUDGET = 3 * 1024 * 1024


def _mime_for_path(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".png":
        return "image/png"
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".webp":
        return "image/webp"
    return "application/octet-stream"


def _bytes_for_inline(path: Path) -> tuple[bytes, str]:
    """Return (bytes, mime_type) suitable for Gemini inline image parts."""
    from PIL import Image

    raw = path.read_bytes()
    mime0 = _mime_for_path(path)
    if mime0 == "application/octet-stream":
        raise ValueError(f"Unsupported image type for Gemini refs: {path}")
    if len(raw) <= _GEMINI_INLINE_BUDGET:
        return raw, mime0

    im = Image.open(path)
    im.load()
    if im.mode in ("RGBA", "LA") or (
        im.mode == "P" and ("transparency" in im.info or im.info.get("transparency") is not None)
    ):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        im = bg
    elif im.mode != "RGB":
        im = im.convert("RGB")

    max_side = 2048
    quality = 88
    while max_side >= 512:
        w, h = im.size
        trial = im
        if max(w, h) > max_side:
            r = max_side / max(w, h)
            trial = im.resize((int(w * r), int(h * r)), Image.Resampling.LANCZOS)
        buf = BytesIO()
        trial.save(buf, format="JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        if len(data) <= _GEMINI_INLINE_BUDGET:
            return data, "image/jpeg"
        if quality > 55:
            quality -= 10
        else:
            quality = 82
            max_side = int(max_side * 0.82)
    data = buf.getvalue()
    return data, "image/jpeg"


def _first_inline_image_bytes(response: Any) -> bytes:
    cands = getattr(response, "candidates", None) or []
    if not cands:
        fb = getattr(response, "prompt_feedback", None)
        raise RuntimeError(f"Gemini returned no candidates (blocked or empty). prompt_feedback={fb!r}")
    parts = getattr(cands[0].content, "parts", None) or []
    for part in parts:
        inline = getattr(part, "inline_data", None)
        if inline is not None:
            data = getattr(inline, "data", None)
            if data:
                return bytes(data)
    raise RuntimeError(
        "Gemini response had no image bytes in candidate parts. "
        "Try `image_generation.gemini_image_model` or fewer reference images."
    )


def generate_gemini_image(
    *,
    api_key: str,
    model: str,
    prompt: str,
    reference_paths: list[Path],
    out_path: Path,
) -> Path:
    """
    Gemini native image output (``response_modalities`` includes IMAGE), optional reference images first.
    Writes raw raster bytes to ``out_path`` (PNG or JPEG depending on model output).
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    client = genai.Client(api_key=api_key)
    parts: list[types.Part] = []
    for p in reference_paths[:_MAX_GEMINI_REF_IMAGES]:
        if not p.is_file():
            continue
        try:
            blob, mime = _bytes_for_inline(p)
        except (OSError, ValueError):
            continue
        parts.append(types.Part.from_bytes(data=blob, mime_type=mime))
    parts.append(
        types.Part.from_text(
            text=(
                "Generate exactly one new illustration image (children's picture-book style). "
                "Use the reference image(s) above only as anchors for character design, palette, and book branding; "
                "do not copy overlaid text or logos as readable typography in the new image. "
                "Scene and composition:\n\n"
                + (prompt or "").strip()
            ),
        )
    )
    contents: list[types.Content] = [types.Content(role="user", parts=parts)]
    config = types.GenerateContentConfig(
        response_modalities=[types.Modality.TEXT, types.Modality.IMAGE],
        temperature=0.9,
    )
    last_err: BaseException | None = None
    for attempt in range(6):
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=config,
            )
            img_bytes = _first_inline_image_bytes(response)
            out_path.write_bytes(img_bytes)
            return out_path
        except APIError as exc:
            last_err = exc
            if int(getattr(exc, "code", 0) or 0) in (429, 503):
                base = min(2.0**attempt, 60.0)
                time.sleep(base + random.uniform(0, 0.35 * base))
                continue
            raise RuntimeError(f"Gemini image API error ({model}): {exc}") from exc
        except OSError as exc:
            last_err = exc
            msg = str(exc).lower()
            if "429" in msg or "503" in msg:
                base = min(2.0**attempt, 60.0)
                time.sleep(base + random.uniform(0, 0.35 * base))
                continue
            raise
    assert last_err is not None
    raise RuntimeError(f"Gemini image generation failed after retries ({model}). {last_err}") from last_err
