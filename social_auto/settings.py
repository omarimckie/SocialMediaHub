from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    buffer_api_key: str
    buffer_org_id: str | None
    buffer_channel_instagram: str | None
    buffer_channel_facebook: str | None
    buffer_channel_pinterest: str | None
    pinterest_board_service_id: str | None
    google_sheet_id: str
    google_service_account_file: Path
    cloudinary_cloud_name: str
    cloudinary_api_key: str
    cloudinary_api_secret: str
    openai_api_key: str
    openai_image_model: str
    replicate_api_token: str | None
    anthropic_api_key: str | None
    manus_api_key: str | None
    gemini_api_key: str | None
    project_root: Path


def load_settings(root: Path | None = None) -> Settings:
    root = root or Path(__file__).resolve().parents[1]
    load_dotenv(root / "env", override=False)
    ga = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json")
    ga_path = Path(ga)
    if not ga_path.is_absolute():
        ga_path = (root / ga_path).resolve()
    return Settings(
        buffer_api_key=os.environ["BUFFER_API_KEY"],
        buffer_org_id=os.environ.get("BUFFER_ORG_ID") or None,
        buffer_channel_instagram=os.environ.get("BUFFER_CHANNEL_INSTAGRAM") or None,
        buffer_channel_facebook=os.environ.get("BUFFER_CHANNEL_FACEBOOK") or None,
        buffer_channel_pinterest=os.environ.get("BUFFER_CHANNEL_PINTEREST") or None,
        pinterest_board_service_id=os.environ.get("PINTEREST_BOARD_SERVICE_ID") or None,
        google_sheet_id=os.environ["GOOGLE_SHEET_ID"],
        google_service_account_file=ga_path,
        cloudinary_cloud_name=os.environ["CLOUDINARY_CLOUD_NAME"],
        cloudinary_api_key=os.environ["CLOUDINARY_API_KEY"],
        cloudinary_api_secret=os.environ["CLOUDINARY_API_SECRET"],
        openai_api_key=os.environ["OPENAI_API_KEY"],
        openai_image_model=os.environ.get("OPENAI_IMAGE_MODEL", "dall-e-3"),
        replicate_api_token=(
            (lambda s: s if s else None)(os.environ.get("REPLICATE_API_TOKEN", "").strip())
        ),
        anthropic_api_key=(
            (lambda s: s if s else None)(os.environ.get("ANTHROPIC_API_KEY", "").strip())
        ),
        manus_api_key=(
            (lambda s: s if s else None)(os.environ.get("MANUS_API_KEY", "").strip())
        ),
        gemini_api_key=(
            (lambda s: s if s else None)(
                (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
            )
        ),
        project_root=root,
    )
