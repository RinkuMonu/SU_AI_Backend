"""Standalone FastAPI entrypoint (API-only) for the `tools/ppt_maker/` PPT Maker module."""

from __future__ import annotations

import sys
from pathlib import Path

# Allow running `python tools/ppt_maker/main.py` directly regardless of working directory
_BACKEND_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from tools.ppt_maker.api.routes import router as ppt_router  # noqa: E402


def create_app() -> FastAPI:
    """Construct the PPT Maker FastAPI app (also mounted directly in `app/main.py`)."""
    application = FastAPI(
        title="DhandaGrow AI PPT Maker Tool",
        description="Modular LLM + Validator + python-pptx generator with slide preview & download.",
        version="1.0.0",
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.include_router(ppt_router)

    @application.get("/health", tags=["Health"])
    async def root_health() -> dict:
        return {"status": "healthy", "service": "DhandaGrow AI PPT Maker Tool"}

    return application


app = create_app()
