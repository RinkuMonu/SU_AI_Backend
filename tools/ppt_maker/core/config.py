"""Configuration loader for the modular PPT Maker inside `tools/ppt_maker/`."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

TOOLS_DIR = Path(__file__).resolve().parent.parent
BACKEND_ROOT = TOOLS_DIR.parent.parent
BACKEND_ENV_FILE = BACKEND_ROOT / ".env"

# Load root backend `.env` (AI_PROVIDER, OPENAI_API_KEY, OPENAI_TEXT_MODEL, etc.)
if BACKEND_ENV_FILE.is_file():
    load_dotenv(BACKEND_ENV_FILE, override=True)


@dataclass(frozen=True)
class ToolsSettings:
    """Immutable runtime settings for the PPT Maker tool."""

    tools_dir: Path
    generated_dir: Path
    ai_provider: str
    openai_api_key: str | None
    openai_text_model: str
    groq_api_key: str | None
    groq_model: str
    request_timeout_seconds: float


@lru_cache(maxsize=1)
def get_settings() -> ToolsSettings:
    """Return cached configuration loaded from root backend `.env`."""
    generated_dir = TOOLS_DIR / "generated"
    generated_dir.mkdir(parents=True, exist_ok=True)

    return ToolsSettings(
        tools_dir=TOOLS_DIR,
        generated_dir=generated_dir,
        ai_provider=os.getenv("AI_PROVIDER", "openai").strip().lower(),
        openai_api_key=os.getenv("OPENAI_API_KEY") or None,
        openai_text_model=os.getenv("OPENAI_TEXT_MODEL", "gpt-4.1-mini"),
        groq_api_key=os.getenv("GROQ_API_KEY") or None,
        groq_model=os.getenv("GROQ_MODEL", "llama-3.1-70b-versatile"),
        request_timeout_seconds=float(os.getenv("TOOLS_LLM_TIMEOUT", "60")),
    )
