from __future__ import annotations

import json
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from zoneinfo import ZoneInfo

from social_auto import cloudinary_upload
from social_auto.book_promo_assets import require_cover_or_aplus
from social_auto.brand_compose import paste_logo_corner
from social_auto.buffer_client import BufferClient
from social_auto.media_render import (
    _logo_path,
    finalize_openai_branded_raster,
    render_branded_text,
    render_template,
)
from social_auto.gemini_images import generate_gemini_image
from social_auto.openai_images import generate_openai_image
from social_auto.replicate_images import generate_replicate_image
from social_auto.optimizer import Guard, optimize_draft_times
from social_auto.optimizer_state import OptimizerState, record_move
from social_auto.publish_log import PublishLogEntry, append_entries, existing_buffer_ids
from social_auto.settings import Settings
from social_auto.sheets import read_table, update_row
from social_auto.slideshow import build_slideshow_video
from social_auto.timeparse import cell_to_datetime, format_sheet_datetime, to_buffer_utc_iso
from social_auto.yaml_config import BufferSplitPushConfig, ImageGenerationConfig, YamlConfig


def _truthy(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    return s in ("1", "true", "yes", "y", "x", "on")


def _norm_status(v: Any) -> str:
    return str(v or "").strip().lower()


def _sheet_post_channels(row: dict[str, Any]) -> list[str]:
    """Networks enabled on the sheet row (post_to_*)."""
    want: list[str] = []
    if _truthy(row.get("post_to_instagram")):
        want.append("instagram")
    if _truthy(row.get("post_to_facebook")):
        want.append("facebook")
    if _truthy(row.get("post_to_pinterest")):
        want.append("pinterest")
    return want


def _split_push(ycfg: YamlConfig) -> BufferSplitPushConfig | None:
    return ycfg.buffer_split_push


def _services_for_row(row: dict[str, Any], *, ycfg: YamlConfig) -> list[str]:
    """Channels for a single-pass create/schedule: sheet intent, optionally capped by buffer_push_services."""
    want = _sheet_post_channels(row)
    if _split_push(ycfg) is not None:
        return want
    allowed = ycfg.buffer_push_services
    if allowed:
        want = [s for s in want if s in allowed]
    return want


def _queued_draft_channels(
    row: dict[str, Any],
    *,
    ycfg: YamlConfig,
    pinterest_followup: bool,
) -> list[str]:
    """Channels for the queued→Buffer draft step (split primary vs Pinterest follow-up)."""
    sheet = _sheet_post_channels(row)
    sp = _split_push(ycfg)
    if sp is None:
        return _services_for_row(row, ycfg=ycfg)
    if pinterest_followup:
        return ["pinterest"] if _truthy(row.get("post_to_pinterest")) else []
    return [s for s in sheet if s in sp.primary_services]


def _service_filtered(services: list[str], only_service: str | None) -> list[str]:
    if not only_service:
        return services
    return [s for s in services if s == only_service]


def _utf16_code_unit_len(s: str) -> int:
    """UTF-16 code unit count (BMP = 1 per char; astral e.g. emoji often = 2). Matches many API '100 char' limits."""
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in s)


def _truncate_to_utf16_units(s: str, max_units: int) -> str:
    out: list[str] = []
    n = 0
    for ch in s:
        add = 2 if ord(ch) > 0xFFFF else 1
        if n + add > max_units:
            break
        out.append(ch)
        n += add
    return "".join(out)


def _resolve_org_id(client: BufferClient, configured: str | None) -> str:
    if configured and configured.strip():
        return configured.strip()
    orgs = client.list_organizations()
    if not orgs:
        raise RuntimeError("No Buffer organizations returned for this API key.")
    if len(orgs) > 1:
        names = ", ".join(f"{o['name']} ({o['id']})" for o in orgs)
        raise RuntimeError(
            "Multiple Buffer organizations found; set BUFFER_ORG_ID in env. Options: " + names
        )
    return str(orgs[0]["id"])


def _channels_by_service(client: BufferClient, org_id: str) -> dict[str, dict[str, Any]]:
    chans = client.list_channels(org_id)
    by: dict[str, dict[str, Any]] = {}
    for c in chans:
        svc = str(c.get("service") or "").strip().lower()
        if svc:
            by[svc] = c
    return by


def _pinterest_board_id(
    client: BufferClient,
    channel_id: str,
    configured: str | None,
    cache_path: Path,
) -> str:
    if configured and configured.strip():
        return configured.strip()
    if cache_path.exists():
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        bid = str(raw.get("pinterest_board_service_id") or "").strip()
        if bid:
            return bid
    boards = client.pinterest_boards(channel_id)
    if not boards:
        raise RuntimeError(
            "No Pinterest boards returned for this channel; set PINTEREST_BOARD_SERVICE_ID in env."
        )
    bid = boards[0]
    cache_path.write_text(
        json.dumps({"pinterest_board_service_id": bid}, indent=2),
        encoding="utf-8",
    )
    return bid


def _build_metadata(
    *,
    service: str,
    caption: str,
    pinterest_board_id: str | None,
    website_url: str | None,
) -> dict[str, Any] | None:
    link = (website_url or "").strip()
    s = service.lower()
    if s == "instagram":
        meta: dict[str, Any] = {"instagram": {"type": "post", "shouldShareToFeed": True}}
        if link:
            meta["instagram"]["link"] = link
        return meta
    if s == "facebook":
        meta = {"facebook": {"type": "post"}}
        if link:
            meta["facebook"]["linkAttachment"] = {"url": link}
        return meta
    if s == "pinterest":
        if not pinterest_board_id:
            raise RuntimeError("Pinterest requires a board id (auto-detect failed).")
        raw_line = caption.strip().splitlines()[0] if caption.strip() else "Pin"
        # Pinterest allows 100; Buffer/API limits often count UTF-16 units, not Python len().
        title = _truncate_to_utf16_units(raw_line, 100).strip() or "Pin"
        assert _utf16_code_unit_len(title) <= 100
        pin: dict[str, Any] = {"boardServiceId": pinterest_board_id, "title": title}
        if link:
            pin["url"] = link
        return {"pinterest": pin}
    return None


def _row_post_shape(row: dict[str, Any]) -> str:
    return str(row.get("post_shape") or "image").strip().lower()


def _merge_dalle_brand_suffix(base: str, suffix: str | None) -> str:
    """Append config-driven style rules to every image model prompt (after sheet openai_prompt)."""
    b = (base or "").strip()
    t = (suffix or "").strip()
    if not t:
        return b
    if b.endswith(t):
        return b
    return f"{b}\n\n{t}".strip()


def _brand_reference_paths(project_root: Path, ig: ImageGenerationConfig) -> list[Path]:
    out: list[Path] = []
    for rel in ig.brand_reference_images:
        p = (project_root / rel).resolve()
        if p.is_file():
            out.append(p)
    return out[:10]


def _merge_replicate_reference_paths(
    project_root: Path,
    ig: ImageGenerationConfig,
    row: dict[str, Any],
    ycfg: YamlConfig,
) -> list[Path]:
    """Global image_generation.brand_reference_images plus theme-specific paths (sheet template_id = theme slug)."""
    base = _brand_reference_paths(project_root, ig)
    seen: set[Any] = {p.resolve() for p in base}
    cq = ycfg.content_queue
    if cq is None or str(row.get("media_mode") or "").strip().lower() != "openai":
        return base[:10]
    slug = str(row.get("template_id") or "").strip()
    if not slug:
        return base[:10]
    tmap = dict(cq.theme_asset_paths)
    for rel in tmap.get(slug, ()):
        p = (project_root / rel).resolve()
        if p.is_file() and p.resolve() not in seen:
            base.append(p)
            seen.add(p.resolve())
        if len(base) >= 10:
            break
    return base[:10]


def _generate_openai_or_replicate_raster(
    *,
    merged_prompt: str,
    raw_out_path: Path,
    settings: Settings,
    ycfg: YamlConfig,
    replicate_reference_paths: list[Path] | None = None,
) -> None:
    ig = ycfg.image_generation
    paths = (
        replicate_reference_paths
        if replicate_reference_paths is not None
        else _brand_reference_paths(settings.project_root, ig)
    )
    paths = paths[:10]
    if ig.provider == "replicate":
        token = settings.replicate_api_token
        if not token:
            raise RuntimeError(
                "config image_generation.provider is 'replicate' but REPLICATE_API_TOKEN is missing in env."
            )
        generate_replicate_image(
            api_token=token,
            model=ig.replicate_model,
            prompt=merged_prompt,
            out_path=raw_out_path,
            reference_paths=paths,
            replicate_input=dict(ig.replicate_input),
        )
        return
    if ig.provider == "gemini":
        key = settings.gemini_api_key
        if not key:
            raise RuntimeError(
                "config image_generation.provider is 'gemini' but GEMINI_API_KEY or GOOGLE_API_KEY is missing in env."
            )
        generate_gemini_image(
            api_key=key,
            model=ig.gemini_image_model,
            prompt=merged_prompt,
            reference_paths=paths,
            out_path=raw_out_path,
        )
        return
    generate_openai_image(
        api_key=settings.openai_api_key,
        model=settings.openai_image_model,
        prompt=merged_prompt,
        out_path=raw_out_path,
    )


def _materialize_media_paths(
    *,
    row: dict[str, Any],
    brand_dir: Path,
    out_dir: Path,
    settings: Settings,
    ycfg: YamlConfig,
) -> list[Path]:
    mode = str(row.get("media_mode") or "").strip().lower()
    shape = _row_post_shape(row)
    post_id = str(row.get("post_id") or "").strip() or "post"
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", post_id)
    out_dir = out_dir / safe_id
    out_dir.mkdir(parents=True, exist_ok=True)
    if mode == "existing":
        p = Path(str(row.get("media_path") or "").strip())
        if not p.exists():
            raise FileNotFoundError(f"media_path does not exist: {p}")
        logo = _logo_path(brand_dir)
        ext = p.suffix.lower()
        if logo and ext in (".png", ".jpg", ".jpeg", ".webp"):
            # Compositing always writes PNG (RGBA); keep a stable name for caching.
            branded = out_dir / "existing_branded.png"
            if branded.exists():
                return [branded]
            paste_logo_corner(base_path=p, logo_path=logo, out_path=branded)
            return [branded]
        return [p]
    if mode == "openai":
        if shape == "text":
            out = out_dir / "openai_text_card.png"
            if out.exists():
                return [out]
            return [render_branded_text(brand_dir=brand_dir, caption=str(row.get("caption") or ""), out=out)]
        prompt = str(row.get("openai_prompt") or "").strip()
        if not prompt:
            raise ValueError("openai_prompt is required for openai image/carousel rows")
        logo = _logo_path(brand_dir)
        ref_paths = _merge_replicate_reference_paths(
            settings.project_root, ycfg.image_generation, row, ycfg
        )
        slug = str(row.get("template_id") or "").strip().lower()
        if slug == "book_promo" and shape in ("image", "carousel"):
            require_cover_or_aplus(
                ref_paths,
                context=f"post_id={row.get('post_id')!r} row={row.get('_row')}",
            )
        if shape == "carousel":
            parts = [s.strip() for s in prompt.split("|||") if s.strip()]
            if len(parts) < 2:
                raise ValueError("carousel openai_prompt must contain 2+ segments separated by |||")
            n_slides = min(len(parts), 6)
            cached: list[Path] = []
            for i in range(n_slides):
                fin = out_dir / f"openai_slide_{i}.png"
                if fin.exists():
                    cached.append(fin)
                else:
                    cached = []
                    break
            if len(cached) == n_slides:
                return cached
            outs: list[Path] = []
            for i, seg in enumerate(parts[:6]):
                raw = out_dir / f"openai_{i}_raw.png"
                fin = out_dir / f"openai_slide_{i}.png"
                _generate_openai_or_replicate_raster(
                    merged_prompt=_merge_dalle_brand_suffix(seg, ycfg.dalle_brand_suffix),
                    raw_out_path=raw,
                    settings=settings,
                    ycfg=ycfg,
                    replicate_reference_paths=ref_paths,
                )
                finalize_openai_branded_raster(raw=raw, out=fin, brand_dir=brand_dir, logo=logo)
                outs.append(fin)
            return outs
        raw = out_dir / "openai_raw.png"
        out = out_dir / "openai_card.png"
        if out.exists():
            return [out]
        _generate_openai_or_replicate_raster(
            merged_prompt=_merge_dalle_brand_suffix(prompt, ycfg.dalle_brand_suffix),
            raw_out_path=raw,
            settings=settings,
            ycfg=ycfg,
            replicate_reference_paths=ref_paths,
        )
        finalize_openai_branded_raster(raw=raw, out=out, brand_dir=brand_dir, logo=logo)
        return [out]
    if mode == "template":
        if not brand_dir.is_dir():
            raise FileNotFoundError(f"Missing brand assets folder: {brand_dir}")
        tid = str(row.get("template_id") or "").strip()
        if not tid:
            raise ValueError("template_id is required when media_mode=template")
        if shape == "text":
            out = out_dir / "template_text.png"
            if out.exists():
                return [out]
            return [render_branded_text(brand_dir=brand_dir, caption=str(row.get("caption") or ""), out=out)]
        out = out_dir / f"template_{tid}.png"
        if out.exists():
            return [out]
        render_template(
            tid,
            brand_dir=brand_dir,
            caption=str(row.get("caption") or ""),
            out=out,
        )
        return [out]
    if mode == "slideshow":
        parts = [Path(p.strip()) for p in str(row.get("media_path") or "").split(";") if p.strip()]
        if len(parts) < 2 or len(parts) > 6:
            raise ValueError("slideshow requires 2-6 paths in media_path separated by ';'")
        for p in parts:
            if not p.exists():
                raise FileNotFoundError(f"slideshow image missing: {p}")
        out = out_dir / "slideshow.mp4"
        return [build_slideshow_video(parts, out)]
    raise ValueError(f"Unsupported media_mode: {mode!r}")


def _buffer_create_post_transient_error(message: str) -> bool:
    """True when Buffer may succeed on retry (CDN/proxy flake fetching media URL)."""
    m = (message or "").lower()
    return any(
        x in m
        for x in (
            "bad gateway",
            "502",
            "503",
            "504",
            "timeout",
            "timed out",
            "fetch image dimensions",
            "failed to fetch",
            "temporarily unavailable",
            "try again",
            "rate limit",
            "too many requests",
        )
    )


def _ensure_public_url(local_path: Path, settings: Settings) -> str:
    s = str(local_path)
    if s.lower().startswith("https://"):
        return s
    cloudinary_upload.configure(
        settings.cloudinary_cloud_name,
        settings.cloudinary_api_key,
        settings.cloudinary_api_secret,
    )
    return cloudinary_upload.upload_file(local_path)


def _create_for_service(
    *,
    client: BufferClient,
    service: str,
    channel_id: str,
    caption: str,
    media_urls: list[str],
    due_utc_iso: str,
    pinterest_board_id: str | None,
    website_url: str | None,
    save_to_draft: bool,
) -> str:
    inp: dict[str, Any] = {
        "text": caption,
        "channelId": channel_id,
        "schedulingType": "automatic",
        "mode": "customScheduled",
        "dueAt": due_utc_iso,
    }
    if save_to_draft:
        inp["saveToDraft"] = True
    if media_urls:
        vid = media_urls[0].lower().endswith((".mp4", ".mov", ".m4v", ".webm"))
        if vid and len(media_urls) == 1:
            inp["assets"] = {"videos": [{"url": media_urls[0]}]}
        else:
            inp["assets"] = {"images": [{"url": u} for u in media_urls]}
    meta = _build_metadata(
        service=service,
        caption=caption,
        pinterest_board_id=pinterest_board_id,
        website_url=website_url,
    )
    if meta:
        inp["metadata"] = meta
    last_msg = ""
    for attempt in range(8):
        res = client.create_post(inp)
        if isinstance(res, dict) and res.get("message"):
            last_msg = str(res.get("message") or "")
            if _buffer_create_post_transient_error(last_msg) and attempt < 7:
                base = min(2.0**attempt, 45.0)
                print(
                    f"[buffer-retry] createPost transient error; sleeping {base:.1f}s "
                    f"(attempt {attempt + 1}/8): {last_msg[:200]}",
                    flush=True,
                )
                time.sleep(base + random.uniform(0, 0.25 * base))
                continue
            raise RuntimeError(f"Buffer createPost error: {last_msg}")
        post = (res or {}).get("post") or {}
        pid = str(post.get("id") or "").strip()
        if not pid:
            raise RuntimeError(f"Buffer createPost returned unexpected payload: {res!r}")
        return pid
    raise RuntimeError(f"Buffer createPost error: {last_msg}")


def _parse_buffer_map(cell: Any) -> dict[str, str]:
    s = str(cell or "").strip()
    if not s:
        return {}
    try:
        raw = json.loads(s)
        if isinstance(raw, dict):
            return {str(k).lower(): str(v) for k, v in raw.items() if v}
    except json.JSONDecodeError:
        pass
    return {}


def run_pipeline(
    *,
    settings: Settings,
    ycfg: YamlConfig,
    dry_run: bool,
    pinterest_followup: bool = False,
    only_service: str | None = None,
    max_posts: int | None = None,
    skip_schedule: bool = False,
) -> None:
    tz = ZoneInfo(ycfg.timezone)
    now = datetime.now(tz=tz)
    brand_dir = settings.project_root / "brand_assets"
    out_dir = settings.project_root / "generated"
    state_path = settings.project_root / "optimizer_state.json"
    pin_cache = settings.project_root / "buffer_channel_cache.json"

    table = read_table(
        sheet_id=settings.google_sheet_id,
        service_account_file=settings.google_service_account_file,
        tab=ycfg.sheet_tab,
    )

    if pinterest_followup and _split_push(ycfg) is None:
        print(
            "[run] --pinterest-followup ignored: set buffer_split_push.enabled in config.yaml",
            flush=True,
        )
    if only_service:
        print(f"[run] service filter enabled: {only_service}", flush=True)

    client: BufferClient | None = None
    by_service: dict[str, dict[str, Any]] = {}
    if not dry_run:
        client = BufferClient(settings.buffer_api_key)
        # Avoid channels listing on every run; it can trigger rate-limit bursts.
        # We prefer explicit BUFFER_CHANNEL_* env ids and keep by_service as fallback-only.
        by_service = {}
        sp = _split_push(ycfg)
        if sp:
            print(
                "buffer_split_push: primary pass uses "
                f"{', '.join(sorted(sp.primary_services))}; "
                "run again with --pinterest-followup for Pinterest drafts.",
                flush=True,
            )
        elif ycfg.buffer_push_services:
            print(
                "buffer_push_services: only "
                f"{', '.join(sorted(ycfg.buffer_push_services))} "
                "(each network is one Buffer API call per row).",
                flush=True,
            )
        if pinterest_followup and sp:
            print("[run] Pinterest follow-up pass (same media as primary).", flush=True)
        if ycfg.image_generation.provider == "replicate":
            print(
                f"[run] Image generation: Replicate model {ycfg.image_generation.replicate_model!r} "
                f"({len(ycfg.image_generation.brand_reference_images)} brand ref path(s) in config).",
                flush=True,
            )
        elif ycfg.image_generation.provider == "gemini":
            print(
                f"[run] Image generation: Gemini model {ycfg.image_generation.gemini_image_model!r} "
                f"({len(ycfg.image_generation.brand_reference_images)} brand ref path(s) in config).",
                flush=True,
            )
        elif ycfg.image_generation.provider == "openai":
            print(
                f"[run] Image generation: OpenAI images ({settings.openai_image_model!r}).",
                flush=True,
            )
    else:
        print("[dry-run] skipping Buffer organization/channel queries.")

    # --- Optimizer (draft rows only; uses historical published metrics in-sheet) ---
    guard = Guard(
        max_shift_hours=ycfg.guardrails.max_shift_hours,
        min_lead_hours=ycfg.guardrails.min_lead_hours,
        max_moves_per_week=ycfg.guardrails.max_moves_per_week,
    )
    st = OptimizerState.load(state_path, now.astimezone(timezone.utc))
    moves_left = max(0, guard.max_moves_per_week - st.moves_used)
    public_rows = [{k: v for k, v in r.items() if k != "_row"} for r in table.rows]
    optimized, consumed = optimize_draft_times(
        rows=public_rows,
        tz=tz,
        now=now,
        guard=guard,
        moves_left=moves_left,
    )
    if consumed:
        if dry_run:
            print(f"[dry-run] optimizer would apply {consumed} schedule shift(s).")
        else:
            for old_r, new_r in zip(table.rows, optimized, strict=True):
                if old_r.get("scheduled_at") != new_r.get("scheduled_at"):
                    row_idx = int(old_r["_row"])
                    merged = dict(new_r)
                    merged["_row"] = row_idx
                    update_row(
                        sheet_id=settings.google_sheet_id,
                        service_account_file=settings.google_service_account_file,
                        tab=ycfg.sheet_tab,
                        row_index=row_idx,
                        row_dict={k: merged[k] for k in merged if not str(k).startswith("_")},
                    )
                    old_r["scheduled_at"] = new_r["scheduled_at"]
            for _ in range(consumed):
                record_move(st)
            st.save(state_path)

    # --- Sync sent Buffer posts -> sheet + published_log.csv ---
    seen_ids = existing_buffer_ids(settings.project_root)
    log_batch: list[PublishLogEntry] = []
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if dry_run:
        sp = _split_push(ycfg)
        pushed_preview = 0
        for r in table.rows:
            st = _norm_status(r.get("status"))
            bid = str(r.get("buffer_update_id") or "").strip()
            bpm = str(r.get("buffer_publish_mode") or "").strip().lower()
            if bpm not in ("draft", "d", "x"):
                continue
            if sp:
                if pinterest_followup:
                    if st != "queued_pinterest":
                        continue
                else:
                    if st != "queued" or bid:
                        continue
            else:
                if st != "queued" or bid:
                    continue
            full_q = _queued_draft_channels(r, ycfg=ycfg, pinterest_followup=pinterest_followup)
            prev_ids = _parse_buffer_map(r.get("buffer_update_id"))
            if only_service:
                want_q = [s for s in full_q if s == only_service and s not in prev_ids]
            else:
                want_q = [s for s in full_q if s not in prev_ids]
            if want_q:
                sh = _row_post_shape(r)
                phase = "Pinterest follow-up" if pinterest_followup and sp else "Primary"
                print(
                    f"[dry-run] ({phase}) would push row {r.get('_row')} post_id={r.get('post_id')} "
                    f"to Buffer drafts on {want_q} (shape={sh})"
                )
                pushed_preview += 1
                if max_posts is not None and pushed_preview >= max_posts:
                    break
        print("[dry-run] skipping Buffer sync + scheduling (no network mutations).")
    elif client is not None:
        sp_live = _split_push(ycfg)
        pushed_live = 0
        for r in table.rows:
            st = _norm_status(r.get("status"))
            bpm = str(r.get("buffer_publish_mode") or "").strip().lower()
            if bpm not in ("draft", "d", "x"):
                continue
            if sp_live:
                if pinterest_followup:
                    if st != "queued_pinterest":
                        continue
                else:
                    if st != "queued":
                        continue
            else:
                if st != "queued":
                    continue
            full_q = _queued_draft_channels(r, ycfg=ycfg, pinterest_followup=pinterest_followup)
            prev_ids = _parse_buffer_map(r.get("buffer_update_id"))
            if only_service:
                want_q = [s for s in full_q if s == only_service and s not in prev_ids]
            else:
                want_q = [s for s in full_q if s not in prev_ids]
            if not want_q:
                if pinterest_followup and sp_live and st == "queued_pinterest":
                    r["status"] = "buffer_draft"
                    update_row(
                        sheet_id=settings.google_sheet_id,
                        service_account_file=settings.google_service_account_file,
                        tab=ycfg.sheet_tab,
                        row_index=int(r["_row"]),
                        row_dict={k: r[k] for k in r if not str(k).startswith("_")},
                    )
                elif not sp_live:
                    required_q = _queued_draft_channels(r, ycfg=ycfg, pinterest_followup=False)
                    if required_q and all(s in prev_ids for s in required_q):
                        r["status"] = "buffer_draft"
                        update_row(
                            sheet_id=settings.google_sheet_id,
                            service_account_file=settings.google_service_account_file,
                            tab=ycfg.sheet_tab,
                            row_index=int(r["_row"]),
                            row_dict={k: r[k] for k in r if not str(k).startswith("_")},
                        )
                continue
            caption_q = str(r.get("caption") or "")
            cell_url_q = str(r.get("website_url") or "").strip()
            default_url_q = (ycfg.default_website_url or "").strip()
            website_url_q = cell_url_q or default_url_q or None
            print(
                f"Queued row {r.get('_row')} post_id={r.get('post_id')} shape={_row_post_shape(r)}: "
                "building media (Replicate or OpenAI + Cloudinary can take several minutes)…",
                flush=True,
            )
            try:
                paths_q = _materialize_media_paths(
                    row=r,
                    brand_dir=brand_dir,
                    out_dir=out_dir,
                    settings=settings,
                    ycfg=ycfg,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"Row {r.get('_row')} (queued) media error [{type(exc).__name__}]: {exc}")
                r["status"] = "failed"
                update_row(
                    sheet_id=settings.google_sheet_id,
                    service_account_file=settings.google_service_account_file,
                    tab=ycfg.sheet_tab,
                    row_index=int(r["_row"]),
                    row_dict={k: r[k] for k in r if not str(k).startswith("_")},
                )
                continue
            urls_q = [_ensure_public_url(p, settings) for p in paths_q]
            if urls_q:
                time.sleep(2.0)
            due_q = to_buffer_utc_iso(now + timedelta(days=30))
            targets_q: list[tuple[str, str]] = []
            if "instagram" in want_q:
                cid = (settings.buffer_channel_instagram or "").strip() or by_service.get("instagram", {}).get("id")
                if not cid:
                    raise RuntimeError("Instagram enabled for a row but BUFFER_CHANNEL_INSTAGRAM is not set.")
                targets_q.append(("instagram", str(cid)))
            if "facebook" in want_q:
                cid = (settings.buffer_channel_facebook or "").strip() or by_service.get("facebook", {}).get("id")
                if not cid:
                    raise RuntimeError("Facebook enabled for a row but BUFFER_CHANNEL_FACEBOOK is not set.")
                targets_q.append(("facebook", str(cid)))
            if "pinterest" in want_q:
                cid = (settings.buffer_channel_pinterest or "").strip() or by_service.get("pinterest", {}).get("id")
                if not cid:
                    raise RuntimeError("Pinterest enabled for a row but BUFFER_CHANNEL_PINTEREST is not set.")
                targets_q.append(("pinterest", str(cid)))
            pin_board_q: str | None = None
            if any(s == "pinterest" for s, _ in targets_q):
                pin_ch = (settings.buffer_channel_pinterest or "").strip() or by_service.get("pinterest", {}).get("id")
                pin_board_q = _pinterest_board_id(
                    client,
                    str(pin_ch),
                    settings.pinterest_board_service_id,
                    pin_cache,
                )
            created_q: dict[str, str] = {}
            for i, (svc, cid) in enumerate(targets_q):
                if i:
                    time.sleep(2.0)
                try:
                    pid = _create_for_service(
                        client=client,
                        service=svc,
                        channel_id=cid,
                        caption=caption_q,
                        media_urls=urls_q,
                        due_utc_iso=due_q,
                        pinterest_board_id=pin_board_q if svc == "pinterest" else None,
                        website_url=website_url_q,
                        save_to_draft=True,
                    )
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError(f"Buffer createPost failed for {svc!r} (draft): {exc}") from exc
                created_q[svc] = pid
            merged_q = {**prev_ids, **created_q}
            r["buffer_update_id"] = json.dumps(merged_q, separators=(",", ":"))
            if sp_live:
                if pinterest_followup:
                    r["status"] = "buffer_draft"
                elif _truthy(r.get("post_to_pinterest")):
                    r["status"] = "queued_pinterest"
                else:
                    r["status"] = "buffer_draft"
            else:
                required_q = _queued_draft_channels(r, ycfg=ycfg, pinterest_followup=False)
                r["status"] = "buffer_draft" if all(s in merged_q for s in required_q) else "queued"
            update_row(
                sheet_id=settings.google_sheet_id,
                service_account_file=settings.google_service_account_file,
                tab=ycfg.sheet_tab,
                row_index=int(r["_row"]),
                row_dict={k: r[k] for k in r if not str(k).startswith("_")},
            )
            print(f"Buffer drafts post_id={r.get('post_id')} -> {created_q} status={r.get('status')!r}")
            time.sleep(3.0)
            pushed_live += 1
            if max_posts is not None and pushed_live >= max_posts:
                break

        for r in table.rows:
            if _norm_status(r.get("status")) != "scheduled":
                continue
            bmap = _parse_buffer_map(r.get("buffer_update_id"))
            if not bmap:
                continue
            want = _sheet_post_channels(r)
            sent_services: set[str] = set()
            for svc in want:
                pid = bmap.get(svc)
                if not pid:
                    continue
                try:
                    post = client.fetch_post(pid)
                except Exception as exc:  # noqa: BLE001
                    hint = ""
                    if "400" in str(exc) or "HTTP 400" in str(exc):
                        hint = " (usually a deleted post or an id from another Buffer account — safe to ignore if the row is old)"
                    print(f"Warning: could not fetch Buffer post {pid} ({svc}): {exc}{hint}")
                    continue
                stt = str(post.get("status") or "").lower()
                if stt != "sent":
                    continue
                sent_services.add(svc)
                link = str(post.get("externalLink") or "").strip()
                if not link:
                    continue
                if pid in seen_ids:
                    continue
                seen_ids.add(pid)
                snippet = str(r.get("caption") or "").replace("\n", " ")[:120]
                log_batch.append(
                    PublishLogEntry(
                        ts_utc=ts,
                        post_id=str(r.get("post_id") or ""),
                        channel_service=svc,
                        buffer_post_id=pid,
                        live_url=link,
                        caption_snippet=snippet,
                    )
                )
            if want and all(s in sent_services for s in want):
                r["status"] = "published"
                update_row(
                    sheet_id=settings.google_sheet_id,
                    service_account_file=settings.google_service_account_file,
                    tab=ycfg.sheet_tab,
                    row_index=int(r["_row"]),
                    row_dict={k: r[k] for k in r if not str(k).startswith("_")},
                )

        if log_batch:
            append_entries(settings.project_root, log_batch)

    if skip_schedule:
        return

    # --- Schedule drafts ---
    for r in table.rows:
        st_raw = _norm_status(r.get("status"))
        if st_raw not in ("", "draft"):
            continue
        if str(r.get("buffer_update_id") or "").strip():
            continue
        st = cell_to_datetime(r.get("scheduled_at"), tz)
        if not st:
            print(f"Skip row {r.get('_row')}: missing scheduled_at")
            continue
        if st <= now:
            print(f"Skip row {r.get('_row')}: scheduled_at is not in the future")
            continue

        want_svc = _service_filtered(_services_for_row(r, ycfg=ycfg), only_service)
        if not want_svc:
            continue

        caption = str(r.get("caption") or "")
        cell_url = str(r.get("website_url") or "").strip()
        default_url = (ycfg.default_website_url or "").strip()
        website_url = cell_url or default_url or None

        if dry_run:
            link_note = ""
            if website_url:
                src = "sheet" if cell_url else "default"
                link_note = f" link={website_url} ({src})"
            print(
                f"[dry-run] would generate media + schedule post_id={r.get('post_id')} "
                f"to {want_svc} at {format_sheet_datetime(st)}{link_note}"
            )
            continue

        assert client is not None
        targets: list[tuple[str, str]] = []
        if "instagram" in want_svc:
            cid = (settings.buffer_channel_instagram or "").strip() or by_service.get("instagram", {}).get("id")
            if not cid:
                raise RuntimeError("Instagram enabled for a row but BUFFER_CHANNEL_INSTAGRAM is not set.")
            targets.append(("instagram", str(cid)))
        if "facebook" in want_svc:
            cid = (settings.buffer_channel_facebook or "").strip() or by_service.get("facebook", {}).get("id")
            if not cid:
                raise RuntimeError("Facebook enabled for a row but BUFFER_CHANNEL_FACEBOOK is not set.")
            targets.append(("facebook", str(cid)))
        if "pinterest" in want_svc:
            cid = (settings.buffer_channel_pinterest or "").strip() or by_service.get("pinterest", {}).get("id")
            if not cid:
                raise RuntimeError("Pinterest enabled for a row but BUFFER_CHANNEL_PINTEREST is not set.")
            targets.append(("pinterest", str(cid)))
        try:
            local_paths = _materialize_media_paths(
                row=r,
                brand_dir=brand_dir,
                out_dir=out_dir,
                settings=settings,
                ycfg=ycfg,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"Row {r.get('_row')} media error [{type(exc).__name__}]: {exc}")
            r["status"] = "failed"
            update_row(
                sheet_id=settings.google_sheet_id,
                service_account_file=settings.google_service_account_file,
                tab=ycfg.sheet_tab,
                row_index=int(r["_row"]),
                row_dict={k: r[k] for k in r if not str(k).startswith("_")},
            )
            continue

        media_urls = [_ensure_public_url(p, settings) for p in local_paths]
        if media_urls:
            time.sleep(2.0)
        due = to_buffer_utc_iso(st)

        pin_board: str | None = None
        if any(s == "pinterest" for s, _ in targets):
            pin_ch = (settings.buffer_channel_pinterest or "").strip() or by_service.get("pinterest", {}).get("id")
            pin_board = _pinterest_board_id(
                client,
                str(pin_ch),
                settings.pinterest_board_service_id,
                pin_cache,
            )

        created: dict[str, str] = {}
        for i, (svc, cid) in enumerate(targets):
            if i:
                time.sleep(2.0)
            try:
                pid = _create_for_service(
                    client=client,
                    service=svc,
                    channel_id=cid,
                    caption=caption,
                    media_urls=media_urls,
                    due_utc_iso=due,
                    pinterest_board_id=pin_board if svc == "pinterest" else None,
                    website_url=website_url,
                    save_to_draft=False,
                )
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"Buffer createPost failed for {svc!r} (scheduled): {exc}") from exc
            created[svc] = pid

        r["buffer_update_id"] = json.dumps(created, separators=(",", ":"))
        r["status"] = "scheduled"
        update_row(
            sheet_id=settings.google_sheet_id,
            service_account_file=settings.google_service_account_file,
            tab=ycfg.sheet_tab,
            row_index=int(r["_row"]),
            row_dict={k: r[k] for k in r if not str(k).startswith("_")},
        )
        print(f"Scheduled post_id={r.get('post_id')} due_at_local={format_sheet_datetime(st)} -> Buffer ids={created}")


def list_buffer_channels(*, api_key: str, org_id: str | None) -> None:
    client = BufferClient(api_key)
    resolved = _resolve_org_id(client, org_id)
    chans = client.list_channels(resolved)
    for c in chans:
        print(f"{c.get('service')}\t{c.get('name')}\t{c.get('id')}")
