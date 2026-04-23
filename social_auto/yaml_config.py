from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class Guardrails:
    max_shift_hours: int
    min_lead_hours: int
    max_moves_per_week: int


@dataclass(frozen=True)
class ClaudeDirectionConfig:
    """Anthropic Claude path for generate-queue caption + openai_prompt JSON (image gen still uses config image_generation)."""

    model: str
    max_tokens: int
    system_prompt: str


@dataclass(frozen=True)
class ManusDirectionConfig:
    """Manus path for generate-queue caption + openai_prompt JSON."""

    agent_profile: str
    timeout_seconds: int
    system_prompt: str


@dataclass(frozen=True)
class ContentQueueConfig:
    posts_per_run: int
    chat_model: str
    tone: str
    # openai: OpenAI chat + JSON. claude: Anthropic Messages API + claude_direction.
    # manus: Manus task API + manus_direction.
    caption_provider: str
    claude_direction: ClaudeDirectionConfig | None
    manus_direction: ManusDirectionConfig | None
    # (media_mode, template_id, post_shape, content_theme). For openai rows, template_id holds the theme slug
    # (e.g. amara_teaches) for sheet traceability; empty string for template media_mode rows.
    mix: tuple[tuple[str, str, str, str], ...]
    # Theme slug -> relative project paths used for vision in generate-queue and extra Replicate refs.
    theme_asset_paths: tuple[tuple[str, tuple[str, ...]], ...]
    book_promo_title: str
    post_to_instagram: bool
    post_to_facebook: bool
    post_to_pinterest: bool
    buffer_save_as_draft: bool
    every_n_days: int | None


def _load_buffer_split_push(raw: Any) -> BufferSplitPushConfig | None:
    if not isinstance(raw, dict) or not bool(raw.get("enabled")):
        return None
    p = raw.get("primary_services")
    if isinstance(p, list) and p:
        ps = frozenset(str(x).strip().lower() for x in p if str(x).strip())
    else:
        ps = frozenset({"instagram", "facebook"})
    ps = frozenset(s for s in ps if s in ("instagram", "facebook", "pinterest"))
    if not ps:
        ps = frozenset({"instagram", "facebook"})
    return BufferSplitPushConfig(primary_services=ps)


def _parse_buffer_push_services(raw: Any) -> frozenset[str] | None:
    """Subset of instagram|facebook|pinterest. None = use sheet row checkboxes only."""
    if not isinstance(raw, list) or not raw:
        return None
    out: set[str] = set()
    for x in raw:
        s = str(x).strip().lower()
        if s in ("instagram", "facebook", "pinterest"):
            out.add(s)
    return frozenset(out) if out else None


@dataclass(frozen=True)
class BufferSplitPushConfig:
    """Two-phase Buffer draft: primary channels first, Pinterest later (separate `run` invocation)."""

    primary_services: frozenset[str]


_DEFAULT_REPLICATE_INPUT: dict[str, Any] = {
    "aspect_ratio": "1:1",
    "output_format": "png",
    "output_quality": 90,
    "guidance": 3.5,
    # Omit `steps` here so a YAML-only `num_inference_steps` can migrate without being shadowed.
}


def _freeze_str_map(d: dict[str, Any]) -> tuple[tuple[str, Any], ...]:
    return tuple(sorted(d.items(), key=lambda kv: kv[0]))


@dataclass(frozen=True)
class ImageGenerationConfig:
    """openai: DALL·E / OpenAI images. replicate: Replicate (e.g. FLUX.2). gemini: Gemini image output + optional refs."""

    provider: str
    replicate_model: str
    replicate_input: tuple[tuple[str, Any], ...]
    brand_reference_images: tuple[str, ...]
    gemini_image_model: str


def _load_image_generation(raw: Any) -> ImageGenerationConfig:
    merged = dict(_DEFAULT_REPLICATE_INPUT)
    brand_refs: list[str] = []
    provider = "openai"
    model = "black-forest-labs/flux-2-flex"
    gemini_model = "gemini-2.5-flash-image"
    if isinstance(raw, dict):
        provider = str(raw.get("provider", "openai")).strip().lower() or "openai"
        model = str(raw.get("replicate_model", model)).strip() or model
        gm = raw.get("gemini_image_model")
        if gm is not None and str(gm).strip():
            gemini_model = str(gm).strip()
        ri = raw.get("replicate_input")
        if isinstance(ri, dict):
            merged.update({str(k): v for k, v in ri.items()})
        br = raw.get("brand_reference_images")
        if isinstance(br, list):
            brand_refs = [str(x).strip() for x in br if str(x).strip()]
    # Migrate legacy key from older configs / SD naming (unknown keys can break the model API).
    if "num_inference_steps" in merged:
        legacy = merged.pop("num_inference_steps")
        if "steps" not in merged:
            merged["steps"] = legacy
    if provider not in ("openai", "replicate", "gemini"):
        raise RuntimeError(
            f"image_generation.provider must be 'openai', 'replicate', or 'gemini'; got {provider!r}"
        )
    return ImageGenerationConfig(
        provider=provider,
        replicate_model=model,
        replicate_input=_freeze_str_map(merged),
        brand_reference_images=tuple(brand_refs),
        gemini_image_model=gemini_model,
    )


def _load_dalle_brand_suffix(raw: Any) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    return s or None


@dataclass(frozen=True)
class YamlConfig:
    timezone: str
    sheet_tab: str
    guardrails: Guardrails
    default_website_url: str | None
    run_times_hint: tuple[str, ...]
    content_queue: ContentQueueConfig | None
    buffer_push_services: frozenset[str] | None
    buffer_split_push: BufferSplitPushConfig | None
    dalle_brand_suffix: str | None
    image_generation: ImageGenerationConfig


def _load_theme_asset_paths(raw: Any) -> tuple[tuple[str, tuple[str, ...]], ...]:
    if not isinstance(raw, dict):
        return ()
    pairs: list[tuple[str, tuple[str, ...]]] = []
    for k, v in raw.items():
        slug = str(k).strip()
        if not slug:
            continue
        paths: list[str] = []
        if isinstance(v, list):
            paths = [str(x).strip() for x in v if str(x).strip()]
        pairs.append((slug, tuple(paths)))
    pairs.sort(key=lambda t: t[0])
    return tuple(pairs)


def _load_mix(raw: Any) -> tuple[tuple[str, str, str, str], ...]:
    if not isinstance(raw, list):
        return ()
    out: list[tuple[str, str, str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        mm = str(item.get("media_mode", "template")).strip().lower()
        tid = str(item.get("template_id", "") or "").strip()
        shape = str(item.get("post_shape", "image") or "image").strip().lower()
        theme = str(item.get("content_theme", item.get("theme", "")) or "").strip()
        out.append((mm, tid, shape, theme))
    return tuple(out)


def _build_mix_from_spec(raw: dict[str, Any]) -> tuple[tuple[str, str, str, str], ...]:
    """Build (media_mode, template_id, post_shape, content_theme) slots from templates_count + openai_count + pools."""
    t_count = max(0, int(raw.get("templates_count", 0)))
    o_count = max(0, int(raw.get("openai_count", 0)))
    if t_count == 0 and o_count == 0:
        o_count = max(1, int(raw.get("posts_per_run", 6)))
    pool = raw.get("template_pool")
    if not isinstance(pool, list) or not pool:
        pool = ["default_branded", "amara_teaching_tip"]
    t_ids = [str(x).strip() for x in pool if str(x).strip()]
    shapes = raw.get("openai_shape_cycle")
    if isinstance(shapes, list) and shapes:
        shape_cycle = tuple(str(s).strip().lower() for s in shapes if str(s).strip())
    else:
        shape_cycle = ("image", "carousel", "text")
    themes = raw.get("openai_theme_cycle")
    if isinstance(themes, list) and themes:
        theme_cycle = tuple(str(t).strip() for t in themes if str(t).strip())
    else:
        theme_cycle = ("amara_teaches", "book_promo", "sickle_cell")
    out: list[tuple[str, str, str, str]] = []
    for i in range(t_count):
        tid = t_ids[i % len(t_ids)]
        out.append(("template", tid, "image", ""))
    for i in range(o_count):
        sh = shape_cycle[i % len(shape_cycle)]
        th = theme_cycle[i % len(theme_cycle)]
        out.append(("openai", th, sh, th))
    return tuple(out)


def _load_claude_direction(raw: Any) -> ClaudeDirectionConfig | None:
    if raw is None or not isinstance(raw, dict):
        return None
    system = str(raw.get("system", "")).strip()
    if not system:
        return None
    mt = raw.get("max_tokens", 2048)
    try:
        max_tokens = max(256, int(mt))
    except (TypeError, ValueError):
        max_tokens = 2048
    model = str(raw.get("model", "claude-sonnet-4-6")).strip() or "claude-sonnet-4-6"
    return ClaudeDirectionConfig(model=model, max_tokens=max_tokens, system_prompt=system)


def _load_manus_direction(raw: Any) -> ManusDirectionConfig | None:
    if raw is None or not isinstance(raw, dict):
        return None
    system = str(raw.get("system", "")).strip()
    if not system:
        return None
    profile = str(raw.get("agent_profile", "manus-1.6")).strip() or "manus-1.6"
    if profile not in ("manus-1.6", "manus-1.6-lite", "manus-1.6-max"):
        profile = "manus-1.6"
    tt = raw.get("timeout_seconds", 180)
    try:
        timeout_seconds = max(30, int(tt))
    except (TypeError, ValueError):
        timeout_seconds = 180
    return ManusDirectionConfig(agent_profile=profile, timeout_seconds=timeout_seconds, system_prompt=system)


def _load_content_queue(raw: Any) -> ContentQueueConfig | None:
    if not isinstance(raw, dict):
        return None
    mix: tuple[tuple[str, str, str, str], ...] = ()
    if raw.get("mix"):
        mix = _load_mix(raw.get("mix"))
    elif raw.get("templates_count") is not None or raw.get("openai_count") is not None:
        mix = _build_mix_from_spec(raw)
    if not mix:
        return None
    tone = str(raw.get("tone") or "").strip()
    if not tone:
        return None
    en = raw.get("every_n_days")
    every_n = int(en) if en is not None and str(en).strip() else None
    bpt = str(raw.get("book_promo_title", "Children Diseases: Sickle Cell") or "").strip()
    cap_prov = str(raw.get("caption_provider", "claude")).strip().lower() or "claude"
    if cap_prov not in ("openai", "claude", "manus"):
        cap_prov = "claude"
    claude_dir = _load_claude_direction(raw.get("claude_direction"))
    manus_dir = _load_manus_direction(raw.get("manus_direction"))
    if cap_prov == "claude":
        if claude_dir is None:
            raise RuntimeError(
                "content_queue.caption_provider is 'claude' but `claude_direction` with a non-empty "
                "`system` block is required in config.yaml."
            )
    if cap_prov == "manus":
        if manus_dir is None:
            raise RuntimeError(
                "content_queue.caption_provider is 'manus' but `manus_direction` with a non-empty "
                "`system` block is required in config.yaml."
            )
    return ContentQueueConfig(
        posts_per_run=max(1, int(raw.get("posts_per_run", len(mix)))),
        chat_model=str(raw.get("chat_model", "gpt-4o-mini")).strip(),
        tone=tone,
        caption_provider=cap_prov,
        claude_direction=claude_dir,
        manus_direction=manus_dir,
        mix=mix,
        theme_asset_paths=_load_theme_asset_paths(raw.get("openai_theme_assets")),
        book_promo_title=bpt or "Children Diseases: Sickle Cell",
        post_to_instagram=bool(raw.get("post_to_instagram", True)),
        post_to_facebook=bool(raw.get("post_to_facebook", True)),
        post_to_pinterest=bool(raw.get("post_to_pinterest", True)),
        buffer_save_as_draft=bool(raw.get("buffer_save_as_draft", False)),
        every_n_days=every_n if every_n and every_n > 0 else None,
    )


def load_yaml_config(path: Path) -> YamlConfig:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    g = data.get("guardrails") or {}
    raw_url = data.get("default_website_url")
    default_url = str(raw_url).strip() if raw_url is not None and str(raw_url).strip() else None
    hints = data.get("run_times_hint")
    if isinstance(hints, list) and hints:
        run_times_hint = tuple(str(h).strip() for h in hints if str(h).strip())
    else:
        run_times_hint = ("09:00", "17:00")
    cq = _load_content_queue(data.get("content_queue"))
    return YamlConfig(
        timezone=str(data.get("timezone", "America/New_York")),
        sheet_tab=str(data.get("sheet_tab", "Posts")),
        guardrails=Guardrails(
            max_shift_hours=int(g.get("max_shift_hours", 2)),
            min_lead_hours=int(g.get("min_lead_hours", 24)),
            max_moves_per_week=int(g.get("max_moves_per_week", 6)),
        ),
        default_website_url=default_url,
        run_times_hint=run_times_hint,
        content_queue=cq,
        buffer_push_services=_parse_buffer_push_services(data.get("buffer_push_services")),
        buffer_split_push=_load_buffer_split_push(data.get("buffer_split_push")),
        dalle_brand_suffix=_load_dalle_brand_suffix(data.get("dalle_brand_suffix")),
        image_generation=_load_image_generation(data.get("image_generation")),
    )
