"""Tests for validation, python-pptx generation, preview rendering, and FastAPI routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Tuple

from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation
import pytest

from tools.ppt_maker.api.routes import get_pipeline_service
from tools.ppt_maker.core.config import ToolsSettings
from tools.ppt_maker.main import create_app
from tools.ppt_maker.schemas.ppt_schemas import PPTGenerationRequest
from tools.ppt_maker.services.pipeline_service import PPTPipelineService
from tools.ppt_maker.services.pptx_service import PPTXGeneratorService
from tools.ppt_maker.services.preview_service import PreviewRendererService
from tools.ppt_maker.services.validator_service import ContentValidationError, ContentValidatorService


def _sample_raw_context() -> Dict[str, Any]:
    return {
        "deck_title": "AI Marketing Growth Strategy",
        "deck_subtitle": "Scaling customer acquisition with automated workflows",
        "summary": "Eight-slide pitch deck covering market opportunity, metrics, charts, and roadmap.",
        "slides": [
            {
                "layout": "title",
                "title": "AI Marketing Growth Strategy",
                "subtitle": "Executive Pitch Deck for Startup Founders",
                "speaker_notes": "Introduce the core vision and agenda.",
            },
            {
                "layout": "stats",
                "title": "Key Market Traction",
                "subtitle": "Strong adoption across SMB and mid-market teams",
                "stats": [
                    {"label": "CAC Reduction", "value": "42%", "detail": "YoY acquisition efficiency"},
                    {"label": "ROAS Lift", "value": "3.4x", "detail": "Automated campaign tuning"},
                    {"label": "Active Brands", "value": "1,250+", "detail": "Across India & SEA"},
                ],
                "bullets": ["Consistent quarterly net dollar retention above 118%."],
                "speaker_notes": "Highlight the ROI metrics driving enterprise interest.",
            },
            {
                "layout": "two_column",
                "title": "Problem vs AI Solution",
                "subtitle": "Replacing fragmented manual tools with unified execution",
                "left_heading": "Current Challenges",
                "left_points": [
                    "Slow manual campaign creation across channels",
                    "Inconsistent brand voice and visual quality",
                ],
                "right_heading": "DhandaGrow AI",
                "right_points": [
                    "End-to-end automated campaign and deck generation",
                    "Built-in validation and brand kit governance",
                ],
                "speaker_notes": "Contrast manual friction against automated velocity.",
            },
            {
                "layout": "chart",
                "title": "Quarterly Pipeline Growth",
                "subtitle": "Projected qualified leads and revenue expansion",
                "chart": {
                    "title": "Quarterly Revenue ($K)",
                    "chart_type": "column",
                    "categories": ["Q1", "Q2", "Q3", "Q4"],
                    "series": [
                        {"name": "Projected", "values": [120, 185, 260, 390]},
                        {"name": "Baseline", "values": [95, 110, 130, 155]},
                    ],
                },
                "bullets": [
                    "Q4 run-rate exceeds 3.2x Q1 baseline.",
                    "Automated onboarding cuts time-to-value by 60%.",
                ],
                "speaker_notes": "Walk through Q1-Q4 acceleration drivers.",
            },
            {
                "layout": "table",
                "title": "Channel Performance Matrix",
                "subtitle": "Cross-channel conversion benchmarks",
                "table": {
                    "headers": ["Channel", "Conversion", "CPA", "Priority"],
                    "rows": [
                        ["Instagram Reels", "4.8%", "$12", "High"],
                        ["LinkedIn Ads", "3.6%", "$28", "High"],
                        ["Search SEO", "5.2%", "$9", "Scale"],
                    ],
                },
                "speaker_notes": "Explain budget allocation across channels.",
            },
            {
                "layout": "timeline",
                "title": "90-Day Rollout Roadmap",
                "subtitle": "Structured implementation across three phases",
                "timeline": [
                    {"phase": "Month 1", "title": "Foundation", "description": "Connect brand kit & social channels"},
                    {"phase": "Month 2", "title": "Automation", "description": "Launch AI campaigns & weekly reporting"},
                    {"phase": "Month 3", "title": "Scale", "description": "Expand paid + creator distribution"},
                ],
                "speaker_notes": "Clarify milestone owners for each 30-day sprint.",
            },
            {
                "layout": "bullets",
                "title": "Strategic Priorities",
                "subtitle": "Focus areas for the next two quarters",
                "bullets": [
                    "Expand self-serve onboarding templates",
                    "Deepen analytics attribution across channels",
                    "Accelerate creator marketplace partnerships",
                ],
                "speaker_notes": "Summarize top execution levers.",
            },
            {
                "layout": "cta",
                "title": "Ready to Accelerate Growth?",
                "subtitle": "Book a demo at dhandagrow.com",
                "bullets": [
                    "Schedule a 15-minute live walkthrough",
                    "Launch your first AI campaign this week",
                ],
                "speaker_notes": "Close with clear next step and contact callout.",
            },
        ],
    }


class _FakeLLMService:
    async def generate_context(self, request: PPTGenerationRequest) -> Tuple[Dict[str, Any], str, str, str | None]:
        return _sample_raw_context(), "fake-llm", "test-model", None


def test_llm_service_fallback_and_strict_mode(tmp_path: Path) -> None:
    from tools.ppt_maker.services.llm_service import LLMContextService, LLMGenerationError
    import asyncio

    no_key_settings = ToolsSettings(
        tools_dir=Path(__file__).resolve().parent.parent,
        generated_dir=tmp_path / "generated",
        ai_provider="openai",
        openai_api_key=None,
        openai_text_model="gpt-4.1-mini",
        groq_api_key=None,
        groq_model="llama-3.1-70b-versatile",
        request_timeout_seconds=5.0,
    )
    svc = LLMContextService(settings=no_key_settings)
    assert svc._auto_provider_order() == ["openai", "groq"]

    # Strict mode raises when no key is available
    strict_req = PPTGenerationRequest(topic="Strict Mode", number_of_slides=5, fallback_on_llm_error=False)
    with pytest.raises(LLMGenerationError):
        asyncio.run(svc.generate_context(strict_req))

    # Fallback mode generates structured deck context + notice
    fb_req = PPTGenerationRequest(topic="Fallback Mode", number_of_slides=6, fallback_on_llm_error=True)
    ctx, provider, model, notice = asyncio.run(svc.generate_context(fb_req))
    assert provider == "fallback-template"
    assert model == "deterministic-v1"
    assert notice is not None
    assert len(ctx["slides"]) == 6


def test_api_key_override_is_never_persisted(tmp_path: Path) -> None:
    test_settings = ToolsSettings(
        tools_dir=Path(__file__).resolve().parent.parent,
        generated_dir=tmp_path / "generated",
        ai_provider="openai",
        openai_api_key=None,
        openai_text_model="gpt-4.1-mini",
        groq_api_key=None,
        groq_model="llama-3.1-70b-versatile",
        request_timeout_seconds=10.0,
    )
    pipeline = PPTPipelineService(settings=test_settings, llm_service=_FakeLLMService())  # type: ignore[arg-type]
    req = PPTGenerationRequest(
        topic="Key Secrecy Check",
        number_of_slides=8,
        api_key_override="sk-secret-do-not-save",
    )
    import asyncio
    res = asyncio.run(pipeline.generate(req))
    metadata_text = (test_settings.generated_dir / res.presentation_id / "metadata.json").read_text(encoding="utf-8")
    assert "sk-secret-do-not-save" not in metadata_text


def test_validator_enforces_slide_count_and_aligns_chart_and_table() -> None:
    validator = ContentValidatorService()
    req = PPTGenerationRequest(topic="AI Marketing", number_of_slides=6, content_density="Concise")
    raw = _sample_raw_context()
    raw["slides"][3]["chart"]["series"][0]["values"] = [100, 200]  # shorter than 4 categories
    raw["slides"][4]["table"]["rows"][0] = ["Instagram Reels", "4.8%"]  # shorter than 4 headers

    context, report = validator.validate(raw, req)
    assert report.is_valid is True
    assert len(context.slides) == 6
    assert context.slides[0].layout == "title"
    assert context.slides[-1].layout == "cta"
    assert len(report.repairs_applied) >= 1


def test_validator_rejects_empty_slides() -> None:
    validator = ContentValidatorService()
    req = PPTGenerationRequest(topic="Empty Test", number_of_slides=5)
    with pytest.raises(ContentValidationError):
        validator.validate({"deck_title": "Test", "slides": []}, req)


def test_pptx_and_preview_generation(tmp_path: Path) -> None:
    validator = ContentValidatorService()
    req = PPTGenerationRequest(
        topic="AI Marketing Growth Strategy",
        number_of_slides=8,
        design_theme="Sunset Glow",
        content_density="In-Depth",
        aspect_ratio="9:16 Vertical",
    )
    context, _ = validator.validate(_sample_raw_context(), req)

    pptx_path = tmp_path / "deck.pptx"
    PPTXGeneratorService().generate_pptx(context, req, pptx_path)
    assert pptx_path.is_file()

    loaded = Presentation(str(pptx_path))
    assert len(loaded.slides) == 8
    assert loaded.slides[0].notes_slide.notes_text_frame.text == "Introduce the core vision and agenda."

    slides_dir = tmp_path / "slides"
    images = PreviewRendererService().render_deck_previews(context, req, slides_dir)
    assert len(images) == 8
    with Image.open(images[0]) as img:
        assert img.size == (720, 1280)


def test_fastapi_endpoints_end_to_end(tmp_path: Path) -> None:
    test_settings = ToolsSettings(
        tools_dir=Path(__file__).resolve().parent.parent,
        generated_dir=tmp_path / "generated",
        ai_provider="openai",
        openai_api_key=None,
        openai_text_model="gpt-4.1-mini",
        groq_api_key=None,
        groq_model="llama-3.1-70b-versatile",
        request_timeout_seconds=10.0,
    )
    pipeline = PPTPipelineService(settings=test_settings, llm_service=_FakeLLMService())  # type: ignore[arg-type]

    app = create_app()
    app.dependency_overrides[get_pipeline_service] = lambda: pipeline
    client = TestClient(app)

    assert client.get("/api/v1/ppt/health").status_code == 200
    assert client.get("/api/v1/ppt/options").status_code == 200

    filtered_opts = client.get(
        "/api/v1/ppt/options",
        params={"section": "templates", "category": "Marketing"},
    )
    assert filtered_opts.status_code == 200
    assert len(filtered_opts.json()["templates"]) == 1

    form_res = client.post(
        "/api/v1/ppt/generate-form",
        data={
            "topic": "Swagger Form Test",
            "number_of_slides": "8",
            "design_theme": "Deep Midnight",
        },
    )
    assert form_res.status_code == 200
    assert form_res.json()["validation"]["is_valid"] is True

    gen_res = client.post(
        "/api/v1/ppt/generate",
        json={"topic": "AI Marketing Growth Strategy", "number_of_slides": 8},
    )
    assert gen_res.status_code == 200
    data = gen_res.json()
    deck_id = data["presentation_id"]
    assert len(data["previews"]) == 8
    assert data["validation"]["is_valid"] is True

    preview_res = client.get(data["preview_url"])
    assert preview_res.status_code == 200
    assert preview_res.json()["presentation_id"] == deck_id

    img_res = client.get(data["previews"][0]["image_url"])
    assert img_res.status_code == 200
    assert img_res.headers["content-type"] == "image/png"

    dl_res = client.get(data["download_url"])
    assert dl_res.status_code == 200
    assert len(dl_res.content) > 10_000

    pdf_res = client.get(f"{data['download_url']}?format=pdf")
    assert pdf_res.status_code == 200
    assert pdf_res.headers["content-type"] == "application/pdf"
    assert pdf_res.content.startswith(b"%PDF")

    val_res = client.post(
        "/api/v1/ppt/validate",
        json={
            "request": {"topic": "AI Marketing Growth Strategy", "number_of_slides": 8},
            "context": data["context"],
        },
    )
    assert val_res.status_code == 200
    assert val_res.json()["validation"]["is_valid"] is True

    rebuild_res = client.post(
        f"/api/v1/ppt/{deck_id}/rebuild",
        json={
            "request": {"topic": "AI Marketing Growth Strategy", "number_of_slides": 8},
            "context": data["context"],
        },
    )
    assert rebuild_res.status_code == 200


def test_root_app_mounts_ppt_router() -> None:
    from app.main import app as root_app

    paths = set(root_app.openapi()["paths"].keys())
    assert "/api/v1/ppt/generate" in paths
    assert "/api/v1/ppt/{presentation_id}/preview" in paths
    assert "/api/v1/ppt/{presentation_id}/download" in paths
