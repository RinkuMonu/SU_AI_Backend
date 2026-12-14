"""Orchestration pipeline connecting LLM generation, validation, PPTX creation, and previews."""

from __future__ import annotations

import json
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List

from tools.ppt_maker.core.config import ToolsSettings, get_settings
from tools.ppt_maker.schemas.ppt_schemas import (
    PPTGenerationRequest,
    PPTGenerationResponse,
    PresentationContext,
    PresentationSummary,
    SlidePreviewItem,
    ValidationReport,
)
from tools.ppt_maker.services.llm_service import LLMContextService
from tools.ppt_maker.services.nlp_parser import apply_nlp_defaults
from tools.ppt_maker.services.pptx_service import PPTXGeneratorService
from tools.ppt_maker.services.preview_service import PreviewRendererService
from tools.ppt_maker.services.validator_service import ContentValidatorService


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", value.strip()).strip("_").lower()
    return (slug[:48] or "presentation")


class PPTPipelineService:
    """Coordinates end-to-end PPT generation, validation, preview rendering, and retrieval."""

    def __init__(
        self,
        settings: ToolsSettings | None = None,
        llm_service: LLMContextService | None = None,
        validator_service: ContentValidatorService | None = None,
        pptx_service: PPTXGeneratorService | None = None,
        preview_service: PreviewRendererService | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.llm_service = llm_service or LLMContextService(self.settings)
        self.validator_service = validator_service or ContentValidatorService()
        self.pptx_service = pptx_service or PPTXGeneratorService()
        self.preview_service = preview_service or PreviewRendererService()

    async def generate(self, request: PPTGenerationRequest) -> PPTGenerationResponse:
        """Execute NLP pre-parser -> LLM generation -> validation -> PPTX creation -> PNG previews."""
        resolved_request = apply_nlp_defaults(request)
        raw_context, provider, model, notice = await self.llm_service.generate_context(resolved_request)
        validated_context, report = self.validator_service.validate(raw_context, resolved_request)
        if notice:
            report.warnings.insert(0, notice)
        return self._materialize_deck(
            request=resolved_request,
            context=validated_context,
            report=report,
            provider=provider,
            model=model,
            notice=notice,
        )

    def rebuild_from_context(
        self,
        request: PPTGenerationRequest,
        raw_context: dict,
        presentation_id: str | None = None,
    ) -> PPTGenerationResponse:
        """Validate edited slide context and rebuild PPTX + PNG previews."""
        validated_context, report = self.validator_service.validate(raw_context, request)
        return self._materialize_deck(
            request=request,
            context=validated_context,
            report=report,
            provider="edited",
            model="user-validated",
            presentation_id=presentation_id,
        )

    def _materialize_deck(
        self,
        request: PPTGenerationRequest,
        context: PresentationContext,
        report: ValidationReport,
        provider: str,
        model: str,
        notice: str | None = None,
        presentation_id: str | None = None,
    ) -> PPTGenerationResponse:
        sanitized_request = request.model_copy(update={"api_key_override": None})
        deck_id = presentation_id or uuid.uuid4().hex[:12]
        deck_dir = self.settings.generated_dir / deck_id
        deck_dir.mkdir(parents=True, exist_ok=True)

        filename = f"{_slugify(context.deck_title)}.pptx"
        pptx_path = deck_dir / filename
        slides_dir = deck_dir / "slides"

        self.pptx_service.generate_pptx(context, sanitized_request, pptx_path)
        self.preview_service.render_deck_previews(context, sanitized_request, slides_dir)

        previews = [
            SlidePreviewItem(
                slide_number=slide.slide_number,
                layout=slide.layout,
                title=slide.title,
                subtitle=slide.subtitle,
                image_url=f"/api/v1/ppt/{deck_id}/slides/{slide.slide_number}.png",
                speaker_notes=slide.speaker_notes,
                content=slide,
            )
            for slide in context.slides
        ]

        response = PPTGenerationResponse(
            presentation_id=deck_id,
            filename=filename,
            created_at=datetime.now(timezone.utc).isoformat(),
            llm_provider=provider,
            llm_model=model,
            llm_notice=notice,
            request=sanitized_request,
            context=context,
            validation=report,
            previews=previews,
            download_url=f"/api/v1/ppt/{deck_id}/download",
            preview_url=f"/api/v1/ppt/{deck_id}/preview",
        )
        (deck_dir / "metadata.json").write_text(response.model_dump_json(indent=2), encoding="utf-8")
        return response

    def get_preview(self, presentation_id: str) -> PPTGenerationResponse:
        """Load persisted metadata and slide previews for `presentation_id`."""
        meta_path = self._resolve_deck_dir(presentation_id) / "metadata.json"
        if not meta_path.is_file():
            raise FileNotFoundError(f"Presentation '{presentation_id}' not found.")
        return PPTGenerationResponse.model_validate_json(meta_path.read_text(encoding="utf-8"))

    def get_pptx_path(self, presentation_id: str) -> tuple[Path, str]:
        """Return `(pptx_file_path, download_filename)` for `presentation_id`."""
        record = self.get_preview(presentation_id)
        pptx_path = self._resolve_deck_dir(presentation_id) / record.filename
        if not pptx_path.is_file():
            raise FileNotFoundError(f"PPTX file missing for presentation '{presentation_id}'.")
        return pptx_path, record.filename

    def get_pdf_path(self, presentation_id: str) -> tuple[Path, str]:
        """Build or return cached multi-page PDF generated from rendered slide previews."""
        record = self.get_preview(presentation_id)
        deck_dir = self._resolve_deck_dir(presentation_id)
        pdf_name = Path(record.filename).with_suffix(".pdf").name
        pdf_path = deck_dir / pdf_name
        if not pdf_path.is_file():
            slide_paths = [
                self.get_slide_image_path(presentation_id, slide.slide_number)
                for slide in record.previews
            ]
            self.preview_service.export_pdf(slide_paths, pdf_path)
        return pdf_path, pdf_name

    def get_slide_image_path(self, presentation_id: str, slide_number: int) -> Path:
        """Return rendered PNG path for a specific slide number."""
        img_path = self._resolve_deck_dir(presentation_id) / "slides" / f"slide_{slide_number}.png"
        if not img_path.is_file():
            raise FileNotFoundError(f"Preview image for slide {slide_number} not found.")
        return img_path

    def list_history(self, limit: int = 20) -> List[PresentationSummary]:
        """List previously generated presentations sorted newest-first."""
        items: List[PresentationSummary] = []
        if not self.settings.generated_dir.is_dir():
            return items

        for meta_file in self.settings.generated_dir.glob("*/metadata.json"):
            try:
                data = json.loads(meta_file.read_text(encoding="utf-8"))
                items.append(
                    PresentationSummary(
                        presentation_id=data["presentation_id"],
                        deck_title=data["context"]["deck_title"],
                        filename=data["filename"],
                        slide_count=len(data["context"]["slides"]),
                        design_theme=data["request"]["design_theme"],
                        created_at=data["created_at"],
                        download_url=data["download_url"],
                        preview_url=data["preview_url"],
                    )
                )
            except Exception:
                continue

        items.sort(key=lambda item: item.created_at, reverse=True)
        return items[:limit]

    def delete_presentation(self, presentation_id: str) -> None:
        """Delete a generated presentation directory from disk."""
        deck_dir = self._resolve_deck_dir(presentation_id)
        if not deck_dir.exists():
            raise FileNotFoundError(f"Presentation '{presentation_id}' not found.")
        shutil.rmtree(deck_dir)

    def _resolve_deck_dir(self, presentation_id: str) -> Path:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{4,64}", presentation_id):
            raise FileNotFoundError("Invalid presentation identifier.")
        return self.settings.generated_dir / presentation_id
