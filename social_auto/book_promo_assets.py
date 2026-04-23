"""book_promo theme: require at least one book-cover or A+ interior reference asset."""

from __future__ import annotations

from pathlib import Path


def path_looks_like_book_cover_or_aplus(path: Path) -> bool:
    """True if filename suggests official cover or Amazon A+ interior page (not logo-only)."""
    s = f"{path.name} {path.stem}".lower()
    if "a+ content" in s:
        return True
    if "book_cover" in s or "book cover" in s:
        return True
    if "book title" in s:
        return True
    if "cover" in s and "book" in s:
        return True
    return False


def paths_include_cover_or_aplus(paths: list[Path]) -> bool:
    return any(path_looks_like_book_cover_or_aplus(p) for p in paths)


def require_cover_or_aplus(paths: list[Path], *, context: str) -> None:
    if paths_include_cover_or_aplus(paths):
        return
    raise RuntimeError(
        f"{context}: book_promo requires at least one reference file that is the **book cover** or an "
        "**A+ Content** interior page (e.g. `book_cover.png`, `book title.png`, `A+ Content.png`, "
        "`A+ Content (1).png`). Add a matching path under `content_queue.openai_theme_assets.book_promo` "
        "in config.yaml and ensure the file exists under `brand_assets/`."
    )
