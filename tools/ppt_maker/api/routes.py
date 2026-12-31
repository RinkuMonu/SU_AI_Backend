"""FastAPI endpoints for PPT generation, validation, preview, and `.pptx` download."""

from __future__ import annotations

from functools import lru_cache
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query
from fastapi.responses import FileResponse

from app.core.security import get_current_user_optional

from tools.ppt_maker.core.themes import get_options_payload
from tools.ppt_maker.schemas.ppt_schemas import (
    PPTGenerationRequest,
    PPTGenerationResponse,
    PresentationSummary,
    ValidateContextRequest,
    ValidateContextResponse,
)
from tools.ppt_maker.services.llm_service import LLMGenerationError
from tools.ppt_maker.services.pipeline_service import PPTPipelineService
from tools.ppt_maker.services.validator_service import ContentValidationError, ContentValidatorService

router = APIRouter(prefix="/api/v1/ppt", tags=["PPT Maker Tool"])


@lru_cache(maxsize=1)
def get_pipeline_service() -> PPTPipelineService:
    """Return singleton `PPTPipelineService` for FastAPI dependency injection."""
    return PPTPipelineService()


@router.get("/health")
async def ppt_health() -> dict:
    """Health check for the modular PPT Maker API."""
    return {"status": "healthy", "service": "DhandaGrow AI PPT Maker Tool"}


@router.get("/options")
async def ppt_options(
    section: Literal[
        "all",
        "themes",
        "font_styles",
        "aspect_ratios",
        "tones",
        "content_densities",
        "presentation_types",
        "categories",
        "languages",
        "templates",
    ] = Query(default="all", description="Return all options or a specific section."),
    category: Optional[
        Literal["Business", "Marketing", "Education", "Finance", "Technology"]
    ] = Query(default=None, description="Optional category filter for starter templates."),
    theme: Optional[
        Literal[
            "Deep Midnight",
            "Sunset Glow",
            "Emerald Growth",
            "Royal Amethyst",
            "Minimalist Slate",
            "Minimal Light",
        ]
    ] = Query(default=None, description="Optional theme filter to inspect a specific palette."),
    search: Optional[str] = Query(
        default=None, description="Optional keyword filter across templates and themes."
    ),
) -> dict:
    """Return supported themes, fonts, aspect ratios, tones, and templates (with optional filters)."""
    return get_options_payload(section=section, category=category, theme=theme, search=search)


def _extract_user_id(current_user) -> Optional[str]:
    if not current_user:
        return None
    if isinstance(current_user, dict):
        uid = str(current_user.get("id") or current_user.get("_id") or "").strip()
    else:
        uid = str(getattr(current_user, "id", "") or "").strip()
    return uid or None


async def _run_generate(
    payload: PPTGenerationRequest,
    pipeline: PPTPipelineService,
    owner_user_id: Optional[str] = None,
) -> PPTGenerationResponse:
    """Execute pipeline and map domain exceptions to HTTP responses."""
    try:
        return await pipeline.generate(payload, owner_user_id=owner_user_id)
    except LLMGenerationError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ContentValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": str(exc),
                "validation": exc.report.model_dump(),
            },
        ) from exc


@router.post("/generate", response_model=PPTGenerationResponse)
async def generate_presentation(
    payload: PPTGenerationRequest,
    pipeline: PPTPipelineService = Depends(get_pipeline_service),
    current_user=Depends(get_current_user_optional),
) -> PPTGenerationResponse:
    """Run full pipeline via JSON body: input -> LLM context -> validation -> visuals -> PPTX -> previews."""
    uid = _extract_user_id(current_user)
    # Auto-fill brand_name from user's Brand Kit only when include_brand_logo is enabled
    if uid and payload.include_brand_logo and not payload.brand_name:
        try:
            from app.core.database import db_manager
            from app.services.brand_service import get_brand_kit_by_owner

            if db_manager.db is not None:
                owner_id = (
                    str(current_user.get("workspace_owner_id") or uid)
                    if isinstance(current_user, dict)
                    else uid
                )
                brand = await get_brand_kit_by_owner(db_manager.db, owner_id)
                if isinstance(brand, dict):
                    b_name = str(
                        brand.get("business_name")
                        or brand.get("brand_name")
                        or brand.get("name")
                        or ""
                    ).strip()
                    if b_name:
                        payload = payload.model_copy(update={"brand_name": b_name[:80]})
        except Exception:
            pass

    result = await _run_generate(payload, pipeline, owner_user_id=uid)
    if uid:
        from app.services.notification_helper import notify_user
        await notify_user(
            user_id=uid,
            notif_type="ppt_maker",
            title="Presentation Ready!",
            message=f"Your PPT '{result.filename}' ({len(result.previews)} slides) is ready to download.",
            action_url="/ppt-maker",
            dedupe_key=f"ppt_{result.presentation_id}",
        )
    return result


@router.post("/generate-form", response_model=PPTGenerationResponse)
async def generate_presentation_from_form(
    topic: str = Form("AI in Digital Marketing", min_length=2, max_length=200),
    presentation_type: Literal[
        "Pitch Deck",
        "Business Sales",
        "Marketing Strategy",
        "Training & Workshop",
        "Quarterly Report",
    ] = Form("Pitch Deck"),
    target_audience: str = Form("Startup Founders"),
    category: Literal["Business", "Marketing", "Education", "Finance", "Technology"] = Form(
        "Business"
    ),
    number_of_slides: int = Form(6, ge=3, le=20),
    language: Literal["English", "Hinglish", "Hindi", "Marathi", "Gujarati"] = Form("English"),
    tone: Literal["Professional", "Inspiring", "Persuasive", "Conversational", "Technical"] = Form(
        "Professional"
    ),
    content_density: Literal["Concise", "Balanced", "In-Depth"] = Form("Balanced"),
    design_theme: Literal[
        "Deep Midnight",
        "Sunset Glow",
        "Emerald Growth",
        "Royal Amethyst",
        "Minimalist Slate",
        "Minimal Light",
    ] = Form("Deep Midnight"),
    font_style: Literal["Modern Sans", "Executive Serif", "Bold Impact"] = Form("Modern Sans"),
    aspect_ratio: Literal["16:9 Widescreen", "4:3 Standard", "9:16 Vertical"] = Form(
        "16:9 Widescreen"
    ),
    key_focus_points: str = Form("Market opportunity, Problem, AI Solution, Metrics, Roadmap"),
    description: str = Form(""),
    include_charts: bool = Form(True),
    include_tables: bool = Form(True),
    include_speaker_notes: bool = Form(True),
    include_cta: bool = Form(True),
    cta_text: str = Form(""),
    include_brand_logo: bool = Form(True),
    brand_name: str = Form(""),
    llm_provider: Literal["auto", "openai", "groq"] = Form("auto"),
    pipeline: PPTPipelineService = Depends(get_pipeline_service),
    current_user=Depends(get_current_user_optional),
) -> PPTGenerationResponse:
    """Swagger-friendly form endpoint with dropdown selectors for every PPT option."""
    payload = PPTGenerationRequest(
        topic=topic,
        presentation_type=presentation_type,
        target_audience=target_audience,
        category=category,
        number_of_slides=number_of_slides,
        language=language,
        tone=tone,
        content_density=content_density,
        design_theme=design_theme,
        font_style=font_style,
        aspect_ratio=aspect_ratio,
        key_focus_points=key_focus_points,
        description=description,
        include_charts=include_charts,
        include_tables=include_tables,
        include_speaker_notes=include_speaker_notes,
        include_cta=include_cta,
        cta_text=cta_text,
        include_brand_logo=include_brand_logo,
        brand_name=brand_name,
        llm_provider=llm_provider,
    )
    return await _run_generate(payload, pipeline, owner_user_id=_extract_user_id(current_user))


@router.post("/validate", response_model=ValidateContextResponse)
async def validate_context(payload: ValidateContextRequest) -> ValidateContextResponse:
    """Validate and normalize raw or edited presentation context without building a deck."""
    validator = ContentValidatorService()
    try:
        context, report = validator.validate(payload.context, payload.request)
        return ValidateContextResponse(validation=report, context=context)
    except ContentValidationError as exc:
        return ValidateContextResponse(validation=exc.report, context=None)


@router.post("/{presentation_id}/rebuild", response_model=PPTGenerationResponse)
async def rebuild_presentation(
    presentation_id: str,
    payload: ValidateContextRequest,
    pipeline: PPTPipelineService = Depends(get_pipeline_service),
    current_user=Depends(get_current_user_optional),
) -> PPTGenerationResponse:
    """Validate updated context JSON and regenerate `.pptx` + slide preview PNGs."""
    try:
        return pipeline.rebuild_from_context(
            request=payload.request,
            raw_context=payload.context,
            presentation_id=presentation_id,
            owner_user_id=_extract_user_id(current_user),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ContentValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": str(exc),
                "validation": exc.report.model_dump(),
            },
        ) from exc


@router.get("/history", response_model=List[PresentationSummary])
async def list_presentations(
    limit: int = Query(default=20, ge=1, le=50),
    pipeline: PPTPipelineService = Depends(get_pipeline_service),
    current_user=Depends(get_current_user_optional),
) -> List[PresentationSummary]:
    """List recently generated presentations owned by the signed-in user."""
    return pipeline.list_history(limit=limit, user_id=_extract_user_id(current_user))


@router.get("/{presentation_id}/preview", response_model=PPTGenerationResponse)
async def get_presentation_preview(
    presentation_id: str,
    pipeline: PPTPipelineService = Depends(get_pipeline_service),
) -> PPTGenerationResponse:
    """Return validated context, validation report, and slide PNG preview URLs."""
    try:
        return pipeline.get_preview(presentation_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{presentation_id}/slides/{slide_number}.png")
async def get_slide_image(
    presentation_id: str,
    slide_number: int,
    pipeline: PPTPipelineService = Depends(get_pipeline_service),
) -> FileResponse:
    """Serve rendered PNG preview image for an individual slide."""
    try:
        img_path = pipeline.get_slide_image_path(presentation_id, slide_number)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(path=str(img_path), media_type="image/png")


@router.get("/{presentation_id}/download")
async def download_presentation(
    presentation_id: str,
    format: Literal["pptx", "pdf"] = Query(default="pptx"),
    pipeline: PPTPipelineService = Depends(get_pipeline_service),
) -> FileResponse:
    """Download the generated `.pptx` or `.pdf` presentation file."""
    try:
        if format == "pdf":
            file_path, filename = pipeline.get_pdf_path(presentation_id)
            media_type = "application/pdf"
        else:
            file_path, filename = pipeline.get_pptx_path(presentation_id)
            media_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(
        path=str(file_path),
        filename=filename,
        media_type=media_type,
    )


@router.delete("/{presentation_id}")
async def delete_presentation(
    presentation_id: str,
    pipeline: PPTPipelineService = Depends(get_pipeline_service),
    current_user=Depends(get_current_user_optional),
) -> dict:
    """Delete a generated presentation by ID (owner only when owned)."""
    try:
        pipeline.delete_presentation(presentation_id, user_id=_extract_user_id(current_user))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"success": True, "presentation_id": presentation_id}
