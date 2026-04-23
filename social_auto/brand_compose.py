from __future__ import annotations

from pathlib import Path

from PIL import Image


def paste_logo_corner(
    *,
    base_path: Path,
    logo_path: Path,
    out_path: Path,
    margin: int = 36,
    max_logo_w: int = 280,
    max_logo_h: int = 140,
) -> Path:
    """Composite brand logo onto bottom-right of an image (RGBA-safe)."""
    base = Image.open(base_path).convert("RGBA")
    logo = Image.open(logo_path).convert("RGBA")
    bw, bh = base.size
    lw, lh = logo.size
    scale = min(max_logo_w / lw, max_logo_h / lh, 1.0)
    nw = max(1, int(lw * scale))
    nh = max(1, int(lh * scale))
    logo = logo.resize((nw, nh), Image.Resampling.LANCZOS)
    ox = bw - margin - nw
    oy = bh - margin - nh
    base.paste(logo, (ox, oy), logo)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    base.convert("RGB").save(out_path, format="PNG")
    return out_path
