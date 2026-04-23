from __future__ import annotations

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv

from social_auto.buffer_client import BufferClient
from social_auto.content_queue import run_generate_queue
from social_auto.pipeline import list_buffer_channels, run_pipeline
from social_auto.settings import load_settings
from social_auto.yaml_config import load_yaml_config


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Buffer + Google Sheets social automation")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Read sheet, optimize drafts, sync publishes, schedule drafts")
    p_run.add_argument("--dry-run", action="store_true", help="Avoid Buffer/Cloudinary/OpenAI calls (sheet writes too).")
    p_run.add_argument(
        "--pinterest-followup",
        action="store_true",
        help="Second pass: push Pinterest drafts for rows in status queued_pinterest (use with buffer_split_push).",
    )
    p_run.add_argument(
        "--service",
        choices=("instagram", "facebook", "pinterest"),
        help="Only create Buffer drafts for one network in this run (helps reduce API burst rate).",
    )
    p_run.add_argument(
        "--max-posts",
        type=int,
        default=0,
        help="Optional safety cap: process at most N queued rows for draft push in this run.",
    )

    sub.add_parser("list-channels", help="Print Buffer channel ids (paste into env)")
    p_ping = sub.add_parser("ping-buffer", help="Lightweight Buffer auth/rate-limit check (no channel listing).")
    p_ping.add_argument(
        "--max-attempts",
        type=int,
        default=2,
        help="Retry attempts for ping check (default: 2).",
    )
    p_ping.add_argument(
        "--max-sleep-seconds",
        type=float,
        default=5.0,
        help="Maximum sleep between retries when rate-limited (default: 5s).",
    )

    p_gen = sub.add_parser(
        "generate-queue",
        help="Draft caption rows (OpenAI or optional Claude) from config and append them to the Posts sheet",
    )
    p_gen.add_argument("--dry-run", action="store_true", help="Print what would be appended; no sheet or API writes.")
    p_gen.add_argument(
        "--force",
        action="store_true",
        help="Run even when content_queue.every_n_days has not elapsed since the last successful append.",
    )
    p_gen.add_argument(
        "--caption-provider",
        choices=("openai", "claude", "manus"),
        default=None,
        help="Override content_queue.caption_provider for this run (claude needs ANTHROPIC_API_KEY, manus needs MANUS_API_KEY).",
    )
    p_smoke = sub.add_parser(
        "smoke-test",
        help="Push at most one queued row as a live end-to-end test (optionally one network).",
    )
    p_smoke.add_argument("--dry-run", action="store_true", help="Preview only.")
    p_smoke.add_argument(
        "--service",
        choices=("all", "instagram", "facebook", "pinterest"),
        default="all",
        help="Test all three services on one row (default) or one specific service.",
    )

    args = parser.parse_args()
    if args.cmd == "list-channels":
        load_dotenv(root / "env", override=False)
        key = os.environ.get("BUFFER_API_KEY", "").strip()
        if not key:
            raise SystemExit("Missing BUFFER_API_KEY in environment or env file")
        org = os.environ.get("BUFFER_ORG_ID") or None
        list_buffer_channels(api_key=key, org_id=org)
        return
    if args.cmd == "ping-buffer":
        load_dotenv(root / "env", override=False)
        key = os.environ.get("BUFFER_API_KEY", "").strip()
        if not key:
            raise SystemExit("Missing BUFFER_API_KEY in environment or env file")
        c = BufferClient(key)
        meta = c.ping(
            max_attempts=max(1, int(args.max_attempts)),
            max_sleep_seconds=max(0.0, float(args.max_sleep_seconds)),
        )
        print(
            "Buffer OK "
            f"(account_id={meta.get('account_id') or '-'}, "
            f"organizations={meta.get('organizations_count')})"
        )
        return
    if args.cmd == "run":
        settings = load_settings(root)
        ycfg = load_yaml_config(root / "config.yaml")
        run_pipeline(
            settings=settings,
            ycfg=ycfg,
            dry_run=bool(args.dry_run),
            pinterest_followup=bool(args.pinterest_followup),
            only_service=(str(args.service).strip().lower() if args.service else None),
            max_posts=(int(args.max_posts) if int(args.max_posts) > 0 else None),
        )
        return
    if args.cmd == "generate-queue":
        settings = load_settings(root)
        ycfg = load_yaml_config(root / "config.yaml")
        run_generate_queue(
            settings=settings,
            ycfg=ycfg,
            dry_run=bool(args.dry_run),
            force=bool(args.force),
            caption_provider_override=args.caption_provider,
        )
        return
    if args.cmd == "smoke-test":
        settings = load_settings(root)
        ycfg = load_yaml_config(root / "config.yaml")
        svc = None if args.service == "all" else str(args.service).strip().lower()
        run_pipeline(
            settings=settings,
            ycfg=ycfg,
            dry_run=bool(args.dry_run),
            only_service=svc,
            max_posts=1,
            skip_schedule=True,
        )
        return

    raise AssertionError("unreachable")


if __name__ == "__main__":
    main()
