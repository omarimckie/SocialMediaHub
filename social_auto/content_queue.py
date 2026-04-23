from __future__ import annotations

import base64
import json
import secrets
from io import BytesIO
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from openai import OpenAI

from social_auto.book_promo_assets import require_cover_or_aplus
from social_auto.manus_api import create_task, wait_for_text_result
from social_auto.settings import Settings
from social_auto.sheets import REQUIRED_COLUMNS, append_rows, read_table
from social_auto.yaml_config import ClaudeDirectionConfig, ContentQueueConfig, ManusDirectionConfig, YamlConfig

_MAX_VISION_IMAGES = 8
# Anthropic Messages API rejects base64 images whose payload exceeds 5 MiB.
_CLAUDE_IMAGE_BYTE_BUDGET = 5 * 1024 * 1024 - 256 * 1024


def _jpeg_bytes_under_budget(path: Path, *, max_bytes: int) -> bytes:
    """Re-encode as JPEG, shrinking until under max_bytes (Claude vision cap)."""
    from PIL import Image

    im = Image.open(path)
    im.load()
    if im.mode != "RGB":
        if im.mode in ("RGBA", "LA") or (
            im.mode == "P"
            and ("transparency" in im.info or im.info.get("transparency") is not None)
        ):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            im = bg
        else:
            im = im.convert("RGB")

    work = im
    max_side = 4096
    quality = 90
    while max_side >= 256:
        w, h = work.size
        trial = work
        if max(w, h) > max_side:
            r = max_side / max(w, h)
            trial = work.resize((int(w * r), int(h * r)), Image.Resampling.LANCZOS)
        buf = BytesIO()
        trial.save(buf, format="JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            return data
        if quality > 45:
            quality -= 7
        else:
            quality = 82
            max_side = int(max_side * 0.8)
    raise RuntimeError(f"Could not compress image under Claude 5 MiB limit: {path}")


def _claude_vision_image_b64_and_mime(path: Path) -> tuple[str, str]:
    """Return (media_type, base64) for Claude vision; shrinks large files to fit API limits."""
    mime = _mime_for_image_path(path)
    raw = path.read_bytes()
    if mime != "application/octet-stream" and len(raw) <= _CLAUDE_IMAGE_BYTE_BUDGET:
        return mime, base64.standard_b64encode(raw).decode("ascii")
    jpeg = _jpeg_bytes_under_budget(path, max_bytes=_CLAUDE_IMAGE_BYTE_BUDGET)
    return "image/jpeg", base64.standard_b64encode(jpeg).decode("ascii")


def _parse_hhmm(s: str) -> time:
    parts = str(s).strip().split(":")
    h = int(parts[0])
    m = int(parts[1]) if len(parts) > 1 else 0
    return time(h % 24, min(m, 59))


def next_schedule_slots(
    *,
    n: int,
    ycfg: YamlConfig,
    now: datetime,
) -> list[datetime]:
    tz = ZoneInfo(ycfg.timezone)
    now_local = now.astimezone(tz)
    earliest = now_local + timedelta(hours=ycfg.guardrails.min_lead_hours)
    hints = ycfg.run_times_hint
    candidates: list[datetime] = []
    for day_offset in range(0, 42):
        day = (now_local.date() + timedelta(days=day_offset))
        for hint in hints:
            t = _parse_hhmm(hint)
            dt = datetime.combine(day, t, tzinfo=tz)
            if dt > earliest:
                candidates.append(dt)
    candidates.sort()
    out: list[datetime] = []
    seen_day: set[Any] = set()
    for dt in candidates:
        if len(out) >= n:
            break
        d = dt.date()
        if d in seen_day:
            continue
        seen_day.add(d)
        out.append(dt)
    if len(out) < n:
        for dt in candidates:
            if len(out) >= n:
                break
            if dt not in out:
                out.append(dt)
    if len(out) < n:
        raise RuntimeError(
            f"Could not find {n} future slot(s); add more run_times_hint entries or widen the date window."
        )
    return out[:n]


def _theme_instructions(
    content_theme: str,
    *,
    book_promo_title: str = "",
) -> str:
    t = (content_theme or "").strip().lower()
    if t == "amara_teaches":
        return (
            " CONTENT THEME (amara_teaches): Pick **one** specific childhood disease or chronic condition for "
            "this whole post (vary across posts—e.g. asthma, type 1 diabetes, sickle cell disease, epilepsy, "
            "juvenile arthritis, food allergies, IBD, cystic fibrosis, cancer care paths, chronic pain—but "
            "only topics you can treat accurately and gently for a family audience). "
            "**Caption = Medi.Mori 'teaching tile' copy** (match the tone of your swipeable lesson posts): "
            "Line 1 = a **short, catchy headline** (playful but clear—question, feeling, or tiny metaphor title). "
            "After a newline, **2–4 sentences** in warm, kid-honest language: introduce **one** concrete idea "
            "(what cells look like, why tiredness happens, what 'stuck' can mean) using **friendly metaphors** "
            "when they help (donuts, crescent moons, little boats, sparkles)—not clinical jargon. "
            "For **carousel** posts, the caption may read like a **series intro** (hook + soft invite to swipe "
            "for the next slides, e.g. learning symptoms together)—still one focused topic for the whole set. "
            "**Amara** is the voice: curious, kind, never scary. Do not diagnose the reader, give dosing or "
            "treatment instructions, or claim cures; you may encourage talking with their care team for medical "
            "decisions. "
            "**Image prompts** (if any): children's-book **educational social** look—soft lavender/pink/purple "
            "gradients, warm yellow accents, subtle sparkle or watercolor texture; Amara on-model from references; "
            "often pair **Amara's expression** with the lesson (bright wave for intro, gentle tiredness for fatigue, "
            "thoughtful concern when explaining pain)—and add **simple diagram or metaphor props** (round smiley red "
            "blood cells, one crescent cell, tiny vessel cross-section, sleepy moon icon) **without** painting "
            "readable words, letters, or logos into the artwork (typeset text lives in the caption/card pipeline). "
            "Never gory or fear-mongering."
        )
    if t == "book_promo":
        title = (book_promo_title or "").strip() or "Children Diseases: Sickle Cell"
        return (
            f" CONTENT THEME (book_promo): Promote the picture book **{title}** — use that **full title by name** "
            "at least once in the caption. Give **one clear, warm reason** families would want this book "
            "(comfort, representation, opening gentle conversations—not hype or false urgency). "
            "MANDATORY for image/carousel: every `openai_prompt` must ground the scene in **at least one** of the "
            "supplied reference images that is clearly the **book cover** or an **A+ Content** interior page—"
            "match composition, characters, and palette from that asset (not logo-only generic scenery). "
            "For a **carousel**, at least **one** slide must read unmistakably as **cover** OR **A+ spread** "
            "from those references (others can extend the same story world). Do not invent readable overlaid type. "
            "Do **not** paste a raw http(s) URL or domain in the caption; a **clickable purchase link** is "
            "attached separately—close with a soft CTA only "
            '(e.g. "Tap the link on this post" / "Find it via the link above").'
        )
    if t == "sickle_cell":
        return (
            " CONTENT THEME (sickle_cell): Center **sickle cell disease** with dignity: community, identity, "
            "small wins, hydration/rest as gentle ideas, advocacy without lecturing. Pair with inclusive "
            "children's-book visuals; no gore, no miracle claims, no dosing. Amara may appear but the focus is "
            "the lived experience of families."
        )
    if t:
        return f" CONTENT THEME ({t!r}): Follow tone rules; align caption and any image prompts with this slug."
    return ""


def _slot_json_schema(
    *,
    media_mode: str,
    template_id: str,
    post_shape: str,
    content_theme: str,
    book_promo_title: str = "",
) -> str:
    tid = (template_id or "").strip().lower()
    sh = (post_shape or "image").strip().lower()
    extra = ""
    if tid in ("amara_book_hero", "mascot_book_hero"):
        extra += (
            " Put a short headline on the first line, then a newline, then 1-2 supporting sentences."
        )
    if tid in ("aplus_interior", "a_plus_content", "aplus_pages"):
        extra += (
            " Put a short headline on the first line, then a newline, then 1-2 lines about the interior pages."
        )
    if media_mode == "openai" and sh == "carousel":
        extra += (
            ' For openai_prompt: give exactly three DALL-E scene prompts separated by "|||" '
            "(same children's-book art style across slides; no text in images). "
            "Each slide should fit the active CONTENT THEME and stay visually consistent with any reference images."
        )
        if (content_theme or "").strip().lower() == "amara_teaches":
            extra += (
                " For **amara_teaches** carousels, model a **three-slide teaching deck**: "
                "slide1 = **hook/intro**—Amara welcoming, upbeat, soft lavender-pink textured background with gentle bokeh/sparkle; "
                "slide2 = **one clear teaching beat**—simple friendly diagram or metaphor visual (e.g. round donut-like red cells, "
                "one crescent cell, or a gentle vessel cross-section) plus Amara whose **expression matches** the idea; "
                "slide3 = **follow-up**—second micro-lesson or 'what it feels like' moment with consistent palette and character. "
                "Premium kid-social illustration; **no legible typography** in the generated frames."
            )
    if media_mode == "openai" and sh == "text":
        extra += (
            " This is a text-only post: set openai_prompt to an empty string. "
            "Caption should read like a short, warm micro-story or teaching moment (under ~400 characters). "
            "It will be typeset on a branded card (your brand palette, logo, footer accent) — keep line breaks "
            "light so it fits a tall social canvas."
        )
        if (content_theme or "").strip().lower() == "amara_teaches":
            extra += (
                " For **amara_teaches** text cards: line1 = **short headline** (catchy teaching title); "
                "after newline = **2–3 tight lines** with one kid-true fact and optional metaphor—same voice as your "
                "swipeable lesson captions."
            )
    if media_mode == "openai" and sh == "image":
        extra += (
            " openai_prompt: one detailed image prompt for a single illustration "
            "(children's book style, bold friendly color, no overlaid text in the image). "
            "Match the CONTENT THEME and the visual language of any attached reference images (characters, "
            "palette, book pages) without copying logos as overlaid text."
        )
        if (content_theme or "").strip().lower() == "amara_teaches":
            extra += (
                " Compose as **one teaching-tile illustration**: Amara + a **simple metaphor or diagram focal** "
                "(cells as round friendly shapes vs one crescent, tiny vessel, sleepy moon shape, etc.), "
                "soft lavender-to-warm-yellow gradient background with light sparkle/watercolor texture, "
                "expression and props **match the headline fact**—still **no readable words** in the image."
            )
    if media_mode == "template":
        extra += " Set openai_prompt to an empty string."
    if media_mode == "openai" and content_theme.strip():
        extra += _theme_instructions(
            content_theme,
            book_promo_title=book_promo_title,
        )
    return (
        f'Return JSON with keys "caption" (string) and "openai_prompt" (string).{extra} '
        f"media_mode={media_mode!r} template_id={template_id!r} post_shape={sh!r} "
        f"content_theme={content_theme!r}."
    )


def _mime_for_image_path(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".png":
        return "image/png"
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".webp":
        return "image/webp"
    return "application/octet-stream"


def _parse_json_object_from_llm(text: str) -> dict[str, Any]:
    """Parse caption/openai_prompt JSON; tolerate markdown fences or leading prose."""
    s = (text or "").strip()
    if "```" in s:
        parts = s.split("```")
        for chunk in parts:
            c = chunk.strip()
            if c.lower().startswith("json"):
                c = c[4:].lstrip()
            if c.startswith("{") and "}" in c:
                s = c
                break
    i = s.find("{")
    j = s.rfind("}")
    if i < 0 or j <= i:
        raise RuntimeError(f"Claude response did not contain JSON object: {s[:500]!r}")
    return json.loads(s[i : j + 1])


def _claude_vision_blocks(paths: list[Path]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for p in paths[:_MAX_VISION_IMAGES]:
        if not p.is_file():
            continue
        mime0 = _mime_for_image_path(p)
        if mime0 == "application/octet-stream":
            continue
        mime, b64 = _claude_vision_image_b64_and_mime(p)
        blocks.append(
            {
                "type": "image",
                "source": {"type": "base64", "media_type": mime, "data": b64},
            }
        )
    return blocks


def _manus_file_parts(paths: list[Path]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for p in paths[:_MAX_VISION_IMAGES]:
        if not p.is_file():
            continue
        mime0 = _mime_for_image_path(p)
        if mime0 == "application/octet-stream":
            continue
        mime, b64 = _claude_vision_image_b64_and_mime(p)
        parts.append(
            {
                "type": "file",
                "file_data": f"data:{mime};base64,{b64}",
                "filename": p.name,
                "mime_type": mime,
            }
        )
    return parts


def _brand_vision_user_suffix(*, media_mode: str) -> str:
    """Extra user-message text when reference images are attached (OpenAI + Claude)."""
    mm = (media_mode or "").strip().lower()
    if mm == "openai":
        return (
            " The following user-attached images are official Medi.Mori brand references "
            "(characters, book cover, interior marketing pages). Study them so openai_prompt describes scenes "
            "that stay on-model for the same character design, age range, and art direction."
        )
    return (
        " The following attached images are official Medi.Mori brand references "
        "(logo, mascot, book and marketing art). Align the caption with this visual identity; "
        "openai_prompt must obey the schema for this slot (for template posts: empty string)."
    )


def _queue_vision_paths(
    *,
    project_root: Path,
    media_mode: str,
    theme_slug: str,
    theme_map: dict[str, tuple[str, ...]],
    brand_ref_rels: tuple[str, ...],
) -> list[Path]:
    """Global image_generation.brand_reference_images, then openai theme assets (deduped). Matches Replicate ref merge."""
    out: list[Path] = []
    seen: set[Any] = set()
    for rel in brand_ref_rels:
        if len(out) >= _MAX_VISION_IMAGES:
            break
        p = (project_root / rel).resolve()
        if p.is_file() and p.resolve() not in seen:
            out.append(p)
            seen.add(p.resolve())
    if (media_mode or "").strip().lower() == "openai" and (theme_slug or "").strip():
        slug = theme_slug.strip()
        for rel in theme_map.get(slug, ()):
            if len(out) >= _MAX_VISION_IMAGES:
                break
            p = (project_root / rel).resolve()
            if p.is_file() and p.resolve() not in seen:
                out.append(p)
                seen.add(p.resolve())
    return out


def _vision_image_parts(paths: list[Path]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for p in paths[:_MAX_VISION_IMAGES]:
        if not p.is_file():
            continue
        mime = _mime_for_image_path(p)
        if mime == "application/octet-stream":
            continue
        b64 = base64.standard_b64encode(p.read_bytes()).decode("ascii")
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "low"},
            }
        )
    return parts


def _call_openai_for_slot(
    *,
    client: OpenAI,
    model: str,
    tone: str,
    media_mode: str,
    template_id: str,
    post_shape: str,
    content_theme: str,
    theme_image_paths: list[Path],
    book_promo_title: str,
) -> tuple[str, str]:
    system = (
        "You write social copy for Medi.Mori, a children's books and wellness publisher. "
        "Follow the tone rules exactly. Output only valid JSON, no markdown.\n\n"
        f"TONE RULES:\n{tone.strip()}"
    )
    user_text = _slot_json_schema(
        media_mode=media_mode,
        template_id=template_id,
        post_shape=post_shape,
        content_theme=content_theme,
        book_promo_title=book_promo_title,
    )
    if theme_image_paths:
        user_text = user_text + _brand_vision_user_suffix(media_mode=media_mode)
        user_content: str | list[dict[str, Any]] = [
            {"type": "text", "text": user_text},
            *_vision_image_parts(theme_image_paths),
        ]
    else:
        user_content = user_text
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ],
        response_format={"type": "json_object"},
        temperature=0.9,
    )
    raw = (resp.choices[0].message.content or "").strip()
    data = json.loads(raw)
    cap = str(data.get("caption", "")).strip()
    op = str(data.get("openai_prompt", "")).strip()
    if not cap:
        raise RuntimeError(f"OpenAI returned empty caption: {raw!r}")
    if media_mode == "openai" and post_shape != "text" and not op:
        raise RuntimeError("OpenAI image/carousel slot requires non-empty openai_prompt in JSON response.")
    if media_mode == "openai" and post_shape == "text":
        op = ""
    if media_mode == "template":
        op = ""
    return cap, op


def _call_claude_for_slot(
    *,
    api_key: str,
    claude: ClaudeDirectionConfig,
    tone: str,
    media_mode: str,
    template_id: str,
    post_shape: str,
    content_theme: str,
    theme_image_paths: list[Path],
    book_promo_title: str,
) -> tuple[str, str]:
    from anthropic import Anthropic

    user_text = _slot_json_schema(
        media_mode=media_mode,
        template_id=template_id,
        post_shape=post_shape,
        content_theme=content_theme,
        book_promo_title=book_promo_title,
    )
    if theme_image_paths:
        user_text = user_text + _brand_vision_user_suffix(media_mode=media_mode)
    system = (
        claude.system_prompt.strip()
        + "\n\n--- Shared Medi.Mori tone & guardrails (apply to caption and image prompts) ---\n"
        + tone.strip()
        + '\n\nRespond with a single JSON object only, keys "caption" and "openai_prompt", valid JSON. '
        "No markdown code fences, no commentary before or after the JSON."
    )
    user_blocks: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
    user_blocks.extend(_claude_vision_blocks(theme_image_paths))
    client = Anthropic(api_key=api_key)
    msg = client.messages.create(
        model=claude.model,
        max_tokens=claude.max_tokens,
        system=system,
        messages=[{"role": "user", "content": user_blocks}],
        temperature=0.9,
    )
    raw_parts: list[str] = []
    for block in msg.content:
        if hasattr(block, "text") and block.text:
            raw_parts.append(block.text)
    raw = "".join(raw_parts).strip()
    data = _parse_json_object_from_llm(raw)
    cap = str(data.get("caption", "")).strip()
    op = str(data.get("openai_prompt", "")).strip()
    if not cap:
        raise RuntimeError(f"Claude returned empty caption: {raw[:800]!r}")
    if media_mode == "openai" and post_shape != "text" and not op:
        raise RuntimeError("Claude image/carousel slot requires non-empty openai_prompt in JSON response.")
    if media_mode == "openai" and post_shape == "text":
        op = ""
    if media_mode == "template":
        op = ""
    return cap, op


def _call_manus_for_slot(
    *,
    api_key: str,
    manus: ManusDirectionConfig,
    tone: str,
    media_mode: str,
    template_id: str,
    post_shape: str,
    content_theme: str,
    theme_image_paths: list[Path],
    book_promo_title: str,
) -> tuple[str, str]:
    user_text = _slot_json_schema(
        media_mode=media_mode,
        template_id=template_id,
        post_shape=post_shape,
        content_theme=content_theme,
        book_promo_title=book_promo_title,
    )
    if theme_image_paths:
        user_text = user_text + _brand_vision_user_suffix(media_mode=media_mode)
    prompt = (
        manus.system_prompt.strip()
        + "\n\n--- Shared Medi.Mori tone & guardrails (apply to caption and image prompts) ---\n"
        + tone.strip()
        + '\n\nRespond with a single JSON object only, keys "caption" and "openai_prompt", valid JSON. '
        "No markdown code fences, no commentary before or after the JSON."
        + "\n\nTASK:\n"
        + user_text
    )
    content_parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    content_parts.extend(_manus_file_parts(theme_image_paths))
    task_id = create_task(
        api_key=api_key,
        message_content=content_parts,
        agent_profile=manus.agent_profile,
        locale="en",
    )
    raw = wait_for_text_result(
        api_key=api_key,
        task_id=task_id,
        timeout_seconds=manus.timeout_seconds,
    ).strip()
    data = _parse_json_object_from_llm(raw)
    cap = str(data.get("caption", "")).strip()
    op = str(data.get("openai_prompt", "")).strip()
    if not cap:
        raise RuntimeError(f"Manus returned empty caption: {raw[:800]!r}")
    if media_mode == "openai" and post_shape != "text" and not op:
        raise RuntimeError("Manus image/carousel slot requires non-empty openai_prompt in JSON response.")
    if media_mode == "openai" and post_shape == "text":
        op = ""
    if media_mode == "template":
        op = ""
    return cap, op


def _truthy_cell(v: bool) -> str:
    return "x" if v else ""


def _row_values(
    *,
    post_id: str,
    scheduled_at: datetime,
    caption: str,
    media_mode: str,
    media_path: str,
    openai_prompt: str,
    template_id: str,
    post_shape: str,
    buffer_publish_mode: str,
    sheet_status: str,
    cq: ContentQueueConfig,
    website_url: str = "",
    caption_provider: str = "",
) -> list[Any]:
    tz = scheduled_at.tzinfo or ZoneInfo("UTC")
    sched_str = scheduled_at.astimezone(tz).strftime("%Y-%m-%d %H:%M")
    row: list[Any] = [
        post_id,
        sched_str,
        caption,
        media_mode,
        media_path,
        openai_prompt,
        template_id,
        _truthy_cell(cq.post_to_instagram),
        _truthy_cell(cq.post_to_facebook),
        _truthy_cell(cq.post_to_pinterest),
        sheet_status,
        "",  # buffer_update_id
        "",  # metric_impressions
        "",  # metric_engagements
        "",  # metric_clicks
        "",  # metric_saves
        "",  # metric_period
        website_url or "",  # website_url (used by Buffer link metadata)
        post_shape,
        buffer_publish_mode,
        (caption_provider or "").strip().lower(),
    ]
    assert len(row) == len(REQUIRED_COLUMNS), (len(row), len(REQUIRED_COLUMNS))
    return row


def _should_skip_due_to_interval(settings: Settings, cq: ContentQueueConfig, dry_run: bool) -> bool:
    if dry_run or not cq.every_n_days:
        return False
    path = settings.project_root / "content_queue_last_run.json"
    if not path.exists():
        return False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        last = datetime.fromisoformat(str(raw.get("last_run_utc", "")))
    except (OSError, ValueError, TypeError):
        return False
    now = datetime.now(timezone.utc)
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if now - last.astimezone(timezone.utc) < timedelta(days=cq.every_n_days):
        print(
            f"Skipping generate-queue: last run was within {cq.every_n_days} day(s). "
            f"Use --force to run anyway."
        )
        return True
    return False


def _write_last_run(settings: Settings) -> None:
    path = settings.project_root / "content_queue_last_run.json"
    path.write_text(
        json.dumps({"last_run_utc": datetime.now(timezone.utc).isoformat()}, indent=2),
        encoding="utf-8",
    )


def run_generate_queue(
    *,
    settings: Settings,
    ycfg: YamlConfig,
    dry_run: bool,
    force: bool,
    caption_provider_override: str | None = None,
) -> None:
    cq = ycfg.content_queue
    if cq is None:
        raise RuntimeError("config.yaml is missing a content_queue block; see the example in config.yaml.")

    if not force and _should_skip_due_to_interval(settings, cq, dry_run):
        return

    tz = ZoneInfo(ycfg.timezone)
    now = datetime.now(tz=tz)
    table = read_table(
        sheet_id=settings.google_sheet_id,
        service_account_file=settings.google_service_account_file,
        tab=ycfg.sheet_tab,
    )
    mix = cq.mix
    if not mix:
        raise RuntimeError("content_queue.mix (or templates_count/openai_count) must define at least one slot.")

    n = max(1, cq.posts_per_run)
    slots = next_schedule_slots(n=n, ycfg=ycfg, now=now)
    start = len(table.rows) % len(mix)

    buf_mode = "draft" if cq.buffer_save_as_draft else ""
    sheet_status = "queued" if cq.buffer_save_as_draft else "draft"

    prov = (caption_provider_override or cq.caption_provider or "openai").strip().lower()
    if prov not in ("openai", "claude", "manus"):
        prov = "claude"
    if prov == "claude":
        if not settings.anthropic_api_key:
            raise RuntimeError(
                "caption_provider is claude but ANTHROPIC_API_KEY is missing in env (add to env file)."
            )
        if cq.claude_direction is None:
            raise RuntimeError(
                "caption_provider is claude but config.yaml is missing `claude_direction` with a non-empty `system` block."
            )
    if prov == "manus":
        if not settings.manus_api_key:
            raise RuntimeError(
                "caption_provider is manus but MANUS_API_KEY is missing in env (add to env file)."
            )
        if cq.manus_direction is None:
            raise RuntimeError(
                "caption_provider is manus but config.yaml is missing `manus_direction` with a non-empty `system` block."
            )
    openai_client: OpenAI | None = None
    if prov == "openai":
        openai_client = OpenAI(api_key=settings.openai_api_key)
    batch: list[list[Any]] = []
    theme_map = dict(cq.theme_asset_paths)
    for i in range(n):
        mode, tid, shape, content_theme = mix[(start + i) % len(mix)]
        media_mode = mode.strip().lower()
        template_id = tid.strip()
        post_shape = shape.strip().lower() if shape else "image"
        theme_slug = content_theme.strip() if media_mode == "openai" else ""
        vision_paths = _queue_vision_paths(
            project_root=settings.project_root,
            media_mode=media_mode,
            theme_slug=theme_slug,
            theme_map=theme_map,
            brand_ref_rels=ycfg.image_generation.brand_reference_images,
        )
        if (
            media_mode == "openai"
            and theme_slug == "book_promo"
            and post_shape != "text"
        ):
            require_cover_or_aplus(
                vision_paths,
                context="generate-queue (book_promo image or carousel slot)",
            )
        purchase_url = (ycfg.default_website_url or "").strip()
        if prov == "claude":
            assert cq.claude_direction is not None
            assert settings.anthropic_api_key
            cap, op = _call_claude_for_slot(
                api_key=settings.anthropic_api_key,
                claude=cq.claude_direction,
                tone=cq.tone,
                media_mode=media_mode,
                template_id=template_id,
                post_shape=post_shape,
                content_theme=theme_slug,
                theme_image_paths=vision_paths,
                book_promo_title=cq.book_promo_title,
            )
        elif prov == "manus":
            assert cq.manus_direction is not None
            assert settings.manus_api_key
            cap, op = _call_manus_for_slot(
                api_key=settings.manus_api_key,
                manus=cq.manus_direction,
                tone=cq.tone,
                media_mode=media_mode,
                template_id=template_id,
                post_shape=post_shape,
                content_theme=theme_slug,
                theme_image_paths=vision_paths,
                book_promo_title=cq.book_promo_title,
            )
        else:
            assert openai_client is not None
            cap, op = _call_openai_for_slot(
                client=openai_client,
                model=cq.chat_model,
                tone=cq.tone,
                media_mode=media_mode,
                template_id=template_id,
                post_shape=post_shape,
                content_theme=theme_slug,
                theme_image_paths=vision_paths,
                book_promo_title=cq.book_promo_title,
            )
        day = now.strftime("%Y%m%d")
        post_id = f"auto-{day}-{secrets.token_hex(2)}"
        wurl = purchase_url if (media_mode == "openai" and theme_slug == "book_promo" and purchase_url) else ""
        row = _row_values(
            post_id=post_id,
            scheduled_at=slots[i],
            caption=cap,
            media_mode=media_mode,
            media_path="",
            openai_prompt=op,
            template_id=template_id,
            post_shape=post_shape,
            buffer_publish_mode=buf_mode,
            sheet_status=sheet_status,
            cq=cq,
            website_url=wurl,
            caption_provider=prov,
        )
        batch.append(row)
        theme_note = f" theme={theme_slug}" if theme_slug else ""
        vis_note = f" vision_refs={len(vision_paths)}" if vision_paths else ""
        print(
            f"Prepared {post_id}: {media_mode} / {template_id or '-'} / {post_shape}{theme_note}{vis_note} "
            f"caption={prov} @ "
            f"{slots[i].strftime('%Y-%m-%d %H:%M')} ({ycfg.timezone}) status={sheet_status!r} buffer={buf_mode or 'schedule'}"
        )

    if dry_run:
        print(f"[dry-run] would append {len(batch)} row(s) to tab {ycfg.sheet_tab!r}.")
        return

    append_rows(
        sheet_id=settings.google_sheet_id,
        service_account_file=settings.google_service_account_file,
        tab=ycfg.sheet_tab,
        rows=batch,
    )
    _write_last_run(settings)
    if cq.buffer_save_as_draft and ycfg.buffer_split_push is not None:
        print(
            f"Appended {len(batch)} row(s). "
            "With buffer_split_push: run `python -m social_auto run` (e.g. 07:00) for primary networks, "
            "then `python -m social_auto run --pinterest-followup` a few hours later (e.g. 10:00) for Pinterest."
        )
    else:
        print(
            f"Appended {len(batch)} row(s). "
            "Run `python -m social_auto run` to push rows with status 'queued' to Buffer as drafts."
        )
