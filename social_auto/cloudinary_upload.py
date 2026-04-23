from __future__ import annotations

import random
import time
from pathlib import Path

import cloudinary
import cloudinary.uploader


def configure(cloud_name: str, api_key: str, api_secret: str) -> None:
    cloudinary.config(cloud_name=cloud_name, api_key=api_key, api_secret=api_secret, secure=True)


def _cloudinary_transient(msg: str) -> bool:
    m = msg.lower()
    return "429" in m or "503" in m or "rate" in m or "too many" in m or "timeout" in m


def upload_file(path: Path) -> str:
    suffix = path.suffix.lower()
    rtype = "video" if suffix in {".mp4", ".mov", ".m4v", ".webm"} else "image"
    last_err: BaseException | None = None
    for attempt in range(8):
        try:
            result = cloudinary.uploader.upload(
                str(path),
                resource_type=rtype,
                use_filename=True,
                unique_filename=True,
                overwrite=False,
            )
            url = result.get("secure_url") or result.get("url")
            if not url:
                raise RuntimeError(f"Cloudinary upload missing URL: {result}")
            return str(url)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if _cloudinary_transient(str(exc)):
                base = min(2.0**attempt, 45.0)
                time.sleep(base + random.uniform(0, 0.35 * base))
                continue
            raise
    assert last_err is not None
    raise last_err
