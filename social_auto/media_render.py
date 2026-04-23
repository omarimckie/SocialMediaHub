from __future__ import annotations

import json
import re
import shutil
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from social_auto.brand_compose import paste_logo_corner


CANVAS = (1080, 1350)


def _first_brand_file(brand_dir: Path, names: tuple[str, ...]) -> Path | None:
    for name in names:
        p = brand_dir / name
        if p.exists():
            return p
    return None


def _logo_path(brand_dir: Path) -> Path | None:
    return _first_brand_file(brand_dir, ("logo.png", "Logo.png", "LOGO.PNG"))


def _amara_path(brand_dir: Path, *, running: bool) -> Path | None:
    if running:
        p = _first_brand_file(brand_dir, ("Amara Running.png", "amara_running.png", "Amara running.png"))
        if p:
            return p
    p = _first_brand_file(brand_dir, ("Amara.png", "amara.png"))
    if p:
        return p
    return _first_brand_file(brand_dir, ("mascot.png", "Mascot.png"))


def _book_hero_cover_path(brand_dir: Path) -> Path | None:
    return _first_brand_file(
        brand_dir,
        ("book_cover.jpg", "book_cover.png", "Book Title.png", "book_title.png", "Book title.png"),
    )


_APLUS_STEM = re.compile(r"^A\+\s*Content(?:\s*\(\s*(\d+)\s*\))?$", re.IGNORECASE)


def _aplus_content_paths(brand_dir: Path) -> list[Path]:
    """Ordered: A+ Content.png, then A+ Content (1).png, (2)… by number."""
    paths = [p for p in brand_dir.glob("A+ Content*.png") if p.is_file()]

    def sort_key(p: Path) -> tuple[int, int]:
        m = _APLUS_STEM.match(p.stem.strip())
        if not m:
            return (2, 0)
        if m.group(1) is None:
            return (0, 0)
        return (1, int(m.group(1)))

    paths.sort(key=sort_key)
    return paths


@dataclass(frozen=True)
class Palette:
    background: str
    primary_text: str
    accent: str
    lavender: str | None
    warm_brown: str | None
    font_title: Path | None
    font_body: Path | None


def load_palette(brand_dir: Path) -> Palette:
    p = brand_dir / "palette.json"
    raw: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))

    def opt_hex(key: str) -> str | None:
        s = str(raw.get(key) or "").strip()
        return s if s else None

    return Palette(
        background=str(raw.get("background", "#0f172a")),
        primary_text=str(raw.get("primary_text", "#f8fafc")),
        accent=str(raw.get("accent", "#38bdf8")),
        lavender=opt_hex("lavender"),
        warm_brown=opt_hex("warm_brown"),
        font_title=(brand_dir / raw["font_title"]).resolve() if raw.get("font_title") else None,
        font_body=(brand_dir / raw["font_body"]).resolve() if raw.get("font_body") else None,
    )


def _font(size: int, prefer: Path | None) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates: list[Path] = []
    if prefer and prefer.exists():
        candidates.append(prefer)
    win = Path(r"C:\Windows\Fonts\arial.ttf")
    if win.exists():
        candidates.append(win)
    for c in candidates:
        try:
            return ImageFont.truetype(str(c), size)
        except OSError:
            continue
    return ImageFont.load_default()


def _paste_fit(canvas: Image.Image, im: Image.Image, box: tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = box
    target_w = x1 - x0
    target_h = y1 - y0
    im = im.convert("RGBA")
    iw, ih = im.size
    scale = min(target_w / iw, target_h / ih)
    nw = max(1, int(iw * scale))
    nh = max(1, int(ih * scale))
    im = im.resize((nw, nh), Image.Resampling.LANCZOS)
    ox = x0 + (target_w - nw) // 2
    oy = y0 + (target_h - nh) // 2
    canvas.paste(im, (ox, oy), im)


def _palette_footer_strip_height(h: int) -> int:
    return max(6, min(16, h // 85))


def apply_brand_footer_strip(*, base_path: Path, brand_dir: Path, out_path: Path) -> Path:
    """Add a thin palette accent bar along the bottom (full width)."""
    pal = load_palette(brand_dir)
    img = Image.open(base_path).convert("RGB")
    draw = ImageDraw.Draw(img)
    w, h = img.size
    sh = _palette_footer_strip_height(h)
    color = pal.lavender or pal.accent
    draw.rectangle([0, h - sh, w, h], fill=color)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def finalize_openai_branded_raster(
    *,
    raw: Path,
    out: Path,
    brand_dir: Path,
    logo: Path | None,
) -> Path:
    """Optional corner logo, then palette footer strip (writes ``out``)."""
    staging = out.with_name(f"{out.stem}_staging{out.suffix}")
    if logo:
        paste_logo_corner(base_path=raw, logo_path=logo, out_path=staging)
    else:
        shutil.copy2(raw, staging)
    apply_brand_footer_strip(base_path=staging, brand_dir=brand_dir, out_path=out)
    try:
        staging.unlink()
    except OSError:
        pass
    return out


def render_branded_text(*, brand_dir: Path, caption: str, out: Path) -> Path:
    """Text-forward graphic: palette background, wrapped caption, logo top-right."""
    pal = load_palette(brand_dir)
    w, h = CANVAS
    img = Image.new("RGB", (w, h), pal.background)
    draw = ImageDraw.Draw(img)
    strip_h = _palette_footer_strip_height(h)
    draw.rectangle([0, h - strip_h, w, h], fill=(pal.lavender or pal.accent))
    margin = 56
    body = _font(44, pal.font_body)
    text = "\n".join(textwrap.wrap(caption.strip() or " ", width=24))
    fill = pal.warm_brown or pal.primary_text
    draw.multiline_text((margin, h // 2 - 200), text, fill=fill, font=body, spacing=14, align="left")
    logo = _logo_path(brand_dir)
    if logo:
        lg = Image.open(logo)
        _paste_fit(img, lg, (w - margin - 220, margin, w - margin, margin + 120))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG")
    return out


def render_default_branded(*, brand_dir: Path, caption: str, out: Path) -> Path:
    pal = load_palette(brand_dir)
    w, h = CANVAS
    img = Image.new("RGB", (w, h), pal.background)
    draw = ImageDraw.Draw(img)
    logo = _logo_path(brand_dir)
    body = _font(40, pal.font_body)
    margin = 56
    text = "\n".join(textwrap.wrap(caption.strip() or " ", width=22))
    branded_body = pal.warm_brown or pal.primary_text
    draw.multiline_text((margin, margin + 40), text, fill=branded_body, font=body, spacing=10)
    if logo:
        lg = Image.open(logo)
        _paste_fit(img, lg, (w - margin - 220, margin, w - margin, margin + 120))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG")
    return out


def render_amara_teaching_tip(*, brand_dir: Path, caption: str, out: Path) -> Path:
    pal = load_palette(brand_dir)
    w, h = CANVAS
    img = Image.new("RGB", (w, h), pal.background)
    draw = ImageDraw.Draw(img)
    margin = 48
    amara = _amara_path(brand_dir, running=False)
    if amara:
        mi = Image.open(amara)
        _paste_fit(img, mi, (margin, h // 2 - 260, 420, h // 2 + 260))
        text_x = 460
    else:
        text_x = margin
    title = _font(46, pal.font_title)
    body = _font(36, pal.font_body)
    tip_heading = "Tip from Amara" if amara else "Quick tip"
    draw.text((text_x, margin + 20), tip_heading, fill=pal.lavender or pal.accent, font=title)
    text = "\n".join(textwrap.wrap(caption.strip() or " ", width=18))
    tip_body = pal.warm_brown or pal.primary_text
    draw.multiline_text((text_x, margin + 110), text, fill=tip_body, font=body, spacing=10)
    logo = _logo_path(brand_dir)
    if logo:
        lg = Image.open(logo)
        _paste_fit(img, lg, (w - margin - 220, margin, w - margin, margin + 120))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG")
    return out


def render_amara_book_hero(*, brand_dir: Path, caption: str, out: Path) -> Path:
    pal = load_palette(brand_dir)
    w, h = CANVAS
    img = Image.new("RGB", (w, h), pal.background)
    draw = ImageDraw.Draw(img)
    margin = 48
    cover_path = _book_hero_cover_path(brand_dir)
    if cover_path:
        ci = Image.open(cover_path)
        _paste_fit(img, ci, (w // 2 - 260, margin + 40, w // 2 + 260, margin + 40 + 720))
    amara_run = _amara_path(brand_dir, running=True)
    if amara_run:
        mi = Image.open(amara_run)
        _paste_fit(img, mi, (margin, h - 520, margin + 360, h - margin))
    title = _font(44, pal.font_title)
    body = _font(34, pal.font_body)
    headline, _, rest = caption.partition("\n")
    headline = headline.strip() or "New from my desk"
    rest = rest.strip()
    draw.text((margin, h - 260), headline, fill=pal.primary_text, font=title)
    if rest:
        t2 = "\n".join(textwrap.wrap(rest, width=26))
        body_fill = pal.warm_brown or pal.primary_text
        draw.multiline_text((margin, h - 200), t2, fill=body_fill, font=body, spacing=8)
    logo = _logo_path(brand_dir)
    if logo:
        lg = Image.open(logo)
        _paste_fit(img, lg, (w - margin - 220, margin, w - margin, margin + 120))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG")
    return out


def render_aplus_interior(*, brand_dir: Path, caption: str, out: Path) -> Path:
    """Interior / marketing pages: ``A+ Content.png`` and ``A+ Content (N).png`` in a 2×2 grid (up to four)."""
    pages = _aplus_content_paths(brand_dir)
    if not pages:
        raise ValueError(
            "template aplus_interior: add A+ Content.png (and optional A+ Content (1).png, …) under brand_assets/"
        )
    pal = load_palette(brand_dir)
    w, h = CANVAS
    img = Image.new("RGB", (w, h), pal.background)
    draw = ImageDraw.Draw(img)
    margin = 48
    headline, _, rest = caption.partition("\n")
    headline = headline.strip() or "A peek inside the book"
    rest = rest.strip()
    title = _font(42, pal.font_title)
    body = _font(30, pal.font_body)
    draw.text((margin, margin), headline, fill=pal.primary_text, font=title)

    # 2×2 grid below headline (leave bottom for caption)
    grid_top = margin + 72
    grid_bottom = h - 220 if rest else h - 120
    mid_x = w // 2
    mid_y = (grid_top + grid_bottom) // 2
    cells = [
        (margin, grid_top, mid_x - 12, mid_y - 8),
        (mid_x + 12, grid_top, w - margin, mid_y - 8),
        (margin, mid_y + 8, mid_x - 12, grid_bottom),
        (mid_x + 12, mid_y + 8, w - margin, grid_bottom),
    ]
    for i, pth in enumerate(pages[:4]):
        ci = Image.open(pth)
        _paste_fit(img, ci, cells[i])

    if rest:
        tip_body = pal.warm_brown or pal.primary_text
        t2 = "\n".join(textwrap.wrap(rest, width=32))
        draw.multiline_text((margin, grid_bottom + 24), t2, fill=tip_body, font=body, spacing=8)

    logo = _logo_path(brand_dir)
    if logo:
        lg = Image.open(logo)
        _paste_fit(img, lg, (w - margin - 220, margin, w - margin, margin + 120))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG")
    return out


def render_mascot_teaching_tip(*, brand_dir: Path, caption: str, out: Path) -> Path:
    """Back-compat alias for :func:`render_amara_teaching_tip`."""
    return render_amara_teaching_tip(brand_dir=brand_dir, caption=caption, out=out)


def render_mascot_book_hero(*, brand_dir: Path, caption: str, out: Path) -> Path:
    """Back-compat alias for :func:`render_amara_book_hero`."""
    return render_amara_book_hero(brand_dir=brand_dir, caption=caption, out=out)


def render_template(template_id: str, *, brand_dir: Path, caption: str, out: Path) -> Path:
    tid = template_id.strip().lower()
    if tid in ("default_branded", "branded_text"):
        if tid == "branded_text":
            return render_branded_text(brand_dir=brand_dir, caption=caption, out=out)
        return render_default_branded(brand_dir=brand_dir, caption=caption, out=out)
    if tid in ("mascot_teaching_tip", "amara_teaching_tip"):
        return render_amara_teaching_tip(brand_dir=brand_dir, caption=caption, out=out)
    if tid in ("mascot_book_hero", "amara_book_hero"):
        return render_amara_book_hero(brand_dir=brand_dir, caption=caption, out=out)
    if tid in ("aplus_interior", "a_plus_content", "aplus_pages"):
        return render_aplus_interior(brand_dir=brand_dir, caption=caption, out=out)
    raise ValueError(f"Unsupported template_id: {template_id!r}")
