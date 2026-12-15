from __future__ import annotations

import json
import os
import threading
import tomllib
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from .translation_styles import (
    DEFAULT_SYSTEM_PROMPT_TEMPLATE,
    SYSTEM_PROMPT_VARIABLES,
    TranslationStyleDefinition,
    list_all_styles,
    normalize_default_style_id,
    sanitize_custom_styles,
    validate_system_prompt_template,
)

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

APP_ENV = os.getenv("MONETA_ENV", "prod").strip().lower() or "prod"
if APP_ENV not in {"dev", "prod"}:
    raise ValueError("MONETA_ENV must be either 'dev' or 'prod'")


def data_dir_for_environment(base_dir: Path, environment: str) -> Path:
    if environment not in {"dev", "prod"}:
        raise ValueError("environment must be either 'dev' or 'prod'")
    return base_dir / ("data-dev" if environment == "dev" else "data")


DATA_DIR = Path(
    os.getenv("MONETA_DATA_DIR", str(data_dir_for_environment(BASE_DIR, APP_ENV)))
).expanduser().resolve()
BOOKS_DIR = DATA_DIR / "books"
SETTINGS_PATH = DATA_DIR / "settings.json"
DEFAULT_HOST = os.getenv("MONETA_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.getenv("MONETA_PORT", "8766" if APP_ENV == "dev" else "8765"))
if not 1 <= DEFAULT_PORT <= 65535:
    raise ValueError("MONETA_PORT must be between 1 and 65535")
APP_VERSION = tomllib.loads((BASE_DIR / "pyproject.toml").read_text(encoding="utf-8"))[
    "project"
]["version"]

_settings_lock = threading.Lock()

ProviderType = Literal["gemini_sub", "chatgpt_sub", "openai", "gemini"]
SpeedProfile = Literal["safe", "balanced", "fast"]


class AppSettings(BaseModel):
    provider: ProviderType = "gemini_sub"
    translation_provider: ProviderType | None = None
    capture_speed: SpeedProfile = "safe"
    gemini_sub_model: str = "gemini-4-hydrogen-low"
    chatgpt_sub_model: str = ""
    openai_api_key: str = ""
    openai_base_url: str = ""
    openai_ocr_model: str = "gpt-6-luna"
    openai_translate_model: str = "gpt-6-luna"
    gemini_api_key: str = ""
    gemini_ocr_model: str = "gemini-3-flash-preview"
    gemini_translate_model: str = "gemini-3-flash-preview"
    ocr_workers: int = Field(default=6, ge=1, le=20)
    translate_workers: int = Field(default=4, ge=1, le=16)
    default_translation_style: str = "auto"
    custom_translation_styles: list[TranslationStyleDefinition] = Field(default_factory=list)
    system_prompt_template: str = ""
    auto_check_updates: bool = True
    auto_download_updates: bool = True

    def effective_openai_key(self) -> str:
        return (self.openai_api_key or os.getenv("OPENAI_API_KEY", "")).strip()

    def effective_openai_base_url(self) -> str | None:
        val = (self.openai_base_url or os.getenv("OPENAI_BASE_URL", "")).strip()
        return val or None

    def effective_gemini_key(self) -> str:
        return (
            self.gemini_api_key
            or os.getenv("GEMINI_API_KEY", "")
            or os.getenv("GOOGLE_API_KEY", "")
        ).strip()


def mask_secret(secret: str) -> str:
    s = (secret or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}...{s[-4:]}"


def is_masked_secret(value: str) -> bool:
    v = (value or "").strip()
    return "..." in v or (bool(v) and set(v) == {"*"})


def load_settings() -> AppSettings:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _settings_lock:
        if SETTINGS_PATH.exists():
            try:
                raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
                return AppSettings.model_validate(raw)
            except Exception:
                return AppSettings()
        return AppSettings()


def save_settings(updates: dict[str, Any]) -> AppSettings:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _settings_lock:
        current = AppSettings()
        if SETTINGS_PATH.exists():
            try:
                current = AppSettings.model_validate(
                    json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
                )
            except Exception:
                pass
        merged = current.model_dump()
        for k, v in updates.items():
            if k not in merged or v is None:
                continue
            if k in ("openai_api_key", "gemini_api_key") and isinstance(v, str):
                if is_masked_secret(v):
                    continue
            if k == "custom_translation_styles":
                merged[k] = [style.model_dump() for style in sanitize_custom_styles(v)]
                continue
            if k == "system_prompt_template" and isinstance(v, str):
                cleaned = v.strip()
                merged[k] = "" if cleaned == DEFAULT_SYSTEM_PROMPT_TEMPLATE.strip() else v
                continue
            merged[k] = v
        validated = AppSettings.model_validate(merged)
        normalized_default = normalize_default_style_id(
            validated.default_translation_style, validated
        )
        if normalized_default != validated.default_translation_style:
            validated = validated.model_copy(
                update={"default_translation_style": normalized_default}
            )
        tmp_path = SETTINGS_PATH.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(validated.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, SETTINGS_PATH)
        return validated


def public_settings_dict(settings: AppSettings | None = None) -> dict[str, Any]:
    from .ai_providers import check_subscription_status

    s = settings or load_settings()
    d = s.model_dump()
    eff_oai = s.effective_openai_key()
    eff_gem = s.effective_gemini_key()
    d["openai_api_key"] = mask_secret(eff_oai)
    d["gemini_api_key"] = mask_secret(eff_gem)
    d["has_openai_key"] = bool(eff_oai)
    d["has_gemini_key"] = bool(eff_gem)
    d["default_translation_style"] = normalize_default_style_id(s.default_translation_style, s)
    d["translation_styles"] = [style.model_dump() for style in list_all_styles(s)]
    d["system_prompt_template"] = s.system_prompt_template
    d["default_system_prompt_template"] = DEFAULT_SYSTEM_PROMPT_TEMPLATE
    d["system_prompt_variables"] = SYSTEM_PROMPT_VARIABLES
    d["system_prompt_warnings"] = validate_system_prompt_template(s.system_prompt_template)
    d["app_env"] = APP_ENV
    d["app_version"] = APP_VERSION
    d["updates_supported"] = APP_ENV == "prod"
    d.update(check_subscription_status())
    return d
