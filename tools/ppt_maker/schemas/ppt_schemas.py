"""Pydantic v2 request, context, validation, and response schemas for the PPT tool."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


SlideLayout = Literal[
    "title",
    "bullets",
    "two_column",
    "stats",
    "chart",
    "table",
    "timeline",
    "cta",
]

ChartType = Literal["column", "bar", "line", "pie"]


class PPTGenerationRequest(BaseModel):
    """Input payload sent from the frontend or Swagger to generate a validated PPTX deck."""

    model_config = ConfigDict(
        populate_by_name=True,
        extra="ignore",
        json_schema_extra={
            "example": {
                "topic": "AI in Digital Marketing",
                "presentation_type": "Pitch Deck",
                "target_audience": "Startup Founders",
                "description": "Highlight automation workflows, ROI metrics, and 90-day rollout.",
                "category": "Business",
                "number_of_slides": 6,
                "language": "English",
                "tone": "Professional",
                "content_density": "Balanced",
                "key_focus_points": "Market opportunity, Problem, AI Solution, Metrics, Roadmap",
                "include_cta": True,
                "cta_text": "Book a demo at dhandagrow.com",
                "design_theme": "Deep Midnight",
                "font_style": "Modern Sans",
                "aspect_ratio": "16:9 Widescreen",
                "include_charts": True,
                "include_tables": True,
                "include_speaker_notes": True,
                "include_brand_logo": True,
                "brand_name": "DhandaGrow AI",
                "llm_provider": "auto",
                "fallback_on_llm_error": True,
            }
        },
    )

    topic: str = Field(..., min_length=2, max_length=200)
    presentation_type: str = Field(
        default="Pitch Deck",
        validation_alias=AliasChoices("presentation_type", "presentationType"),
    )
    target_audience: str = Field(
        default="Professionals",
        validation_alias=AliasChoices("target_audience", "targetAudience"),
    )
    description: str = Field(default="", max_length=1500)
    category: str = Field(default="Business", max_length=80)
    number_of_slides: Optional[int] = Field(
        default=None,
        ge=3,
        le=20,
        validation_alias=AliasChoices("number_of_slides", "numberOfSlides"),
    )
    language: str = Field(default="English", max_length=50)
    tone: str = Field(default="Professional", max_length=50)
    content_density: str = Field(
        default="Balanced",
        validation_alias=AliasChoices("content_density", "contentDensity"),
    )
    key_focus_points: str = Field(
        default="",
        max_length=800,
        validation_alias=AliasChoices("key_focus_points", "keyFocusPoints"),
    )
    include_cta: bool = Field(
        default=True,
        validation_alias=AliasChoices("include_cta", "includeCta"),
    )
    cta_text: str = Field(
        default="",
        max_length=250,
        validation_alias=AliasChoices("cta_text", "ctaText"),
    )
    design_theme: str = Field(
        default="Auto",
        validation_alias=AliasChoices("design_theme", "designTheme"),
    )
    font_style: str = Field(
        default="Modern Sans",
        validation_alias=AliasChoices("font_style", "fontStyle"),
    )
    aspect_ratio: str = Field(
        default="Auto",
        validation_alias=AliasChoices("aspect_ratio", "aspectRatio"),
    )
    layout_style: str = Field(
        default="Auto",
        validation_alias=AliasChoices("layout_style", "layoutStyle"),
    )
    media_urls: List[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("media_urls", "mediaUrls"),
    )
    include_charts: bool = Field(
        default=True,
        validation_alias=AliasChoices("include_charts", "includeCharts"),
    )
    include_tables: bool = Field(
        default=True,
        validation_alias=AliasChoices("include_tables", "includeTables"),
    )
    include_speaker_notes: bool = Field(
        default=True,
        validation_alias=AliasChoices("include_speaker_notes", "includeSpeakerNotes"),
    )
    include_brand_logo: bool = Field(
        default=True,
        validation_alias=AliasChoices("include_brand_logo", "includeBrandLogo"),
    )
    brand_name: str = Field(
        default="",
        max_length=80,
        validation_alias=AliasChoices("brand_name", "brandName"),
    )
    llm_provider: Literal["auto", "openai", "groq"] = Field(default="auto")
    api_key_override: Optional[str] = Field(default=None, exclude=True, repr=False, max_length=256)
    fallback_on_llm_error: bool = Field(default=True)

    @field_validator("topic", "brand_name", "target_audience", "cta_text", mode="before")
    @classmethod
    def _strip_text(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("presentation_type", mode="before")
    @classmethod
    def _normalize_presentation_type(cls, value: object) -> str:
        if not isinstance(value, str) or not value.strip() or value.strip().lower() == "select type":
            return "Business Presentation"
        return value.strip()


class ChartSeries(BaseModel):
    """Single data series for a slide chart."""

    name: str = Field(..., min_length=1, max_length=60)
    values: List[float] = Field(..., min_length=1)


class ChartData(BaseModel):
    """Structured chart specification rendered as native PowerPoint chart + PNG preview."""

    title: str = Field(default="Performance Overview", max_length=120)
    chart_type: ChartType = Field(default="column")
    categories: List[str] = Field(..., min_length=2, max_length=8)
    series: List[ChartSeries] = Field(..., min_length=1, max_length=3)


class TableData(BaseModel):
    """Structured table specification for tabular slides."""

    headers: List[str] = Field(..., min_length=2, max_length=5)
    rows: List[List[str]] = Field(..., min_length=1, max_length=6)


class StatItem(BaseModel):
    """KPI stat card item."""

    label: str = Field(..., min_length=1, max_length=50)
    value: str = Field(..., min_length=1, max_length=30)
    detail: str = Field(default="", max_length=90)


class TimelineStep(BaseModel):
    """Milestone card for timeline/roadmap slides."""

    phase: str = Field(..., min_length=1, max_length=30)
    title: str = Field(..., min_length=1, max_length=60)
    description: str = Field(default="", max_length=140)


class SlideContent(BaseModel):
    """Validated content model for an individual slide."""

    slide_number: int = Field(..., ge=1)
    layout: SlideLayout = Field(default="bullets")
    title: str = Field(..., min_length=1, max_length=140)
    subtitle: str = Field(default="", max_length=220)
    bullets: List[str] = Field(default_factory=list)
    left_heading: str = Field(default="", max_length=80)
    left_points: List[str] = Field(default_factory=list)
    right_heading: str = Field(default="", max_length=80)
    right_points: List[str] = Field(default_factory=list)
    stats: List[StatItem] = Field(default_factory=list)
    chart: Optional[ChartData] = None
    table: Optional[TableData] = None
    timeline: List[TimelineStep] = Field(default_factory=list)
    speaker_notes: str = Field(default="", max_length=1000)
    image_query: str = Field(default="", max_length=200)


class PresentationContext(BaseModel):
    """Complete structured slide deck context generated by the LLM and validated."""

    deck_title: str = Field(..., min_length=2, max_length=160)
    deck_subtitle: str = Field(default="", max_length=240)
    summary: str = Field(default="", max_length=500)
    slides: List[SlideContent] = Field(..., min_length=3, max_length=20)


class ValidationReport(BaseModel):
    """Detailed validation outcome explaining checks, warnings, and repairs."""

    is_valid: bool
    score: int = Field(..., ge=0, le=100)
    checks_passed: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    repairs_applied: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)


class SlidePreviewItem(BaseModel):
    """Preview representation of a single generated slide."""

    slide_number: int
    layout: SlideLayout
    title: str
    subtitle: str
    image_url: str
    speaker_notes: str
    content: SlideContent


class PPTGenerationResponse(BaseModel):
    """Response returned after LLM generation, validation, PPTX build, and preview render."""

    presentation_id: str
    filename: str
    created_at: str
    llm_provider: str
    llm_model: str
    llm_notice: Optional[str] = None
    request: PPTGenerationRequest
    context: PresentationContext
    validation: ValidationReport
    previews: List[SlidePreviewItem]
    download_url: str
    preview_url: str
    owner_user_id: Optional[str] = None


class ValidateContextRequest(BaseModel):
    """Payload to validate an arbitrary or edited PresentationContext."""

    request: PPTGenerationRequest
    context: Dict


class ValidateContextResponse(BaseModel):
    """Response from standalone validation endpoint."""

    validation: ValidationReport
    context: Optional[PresentationContext] = None


class PresentationSummary(BaseModel):
    """Lightweight entry for listing previously generated presentations."""

    presentation_id: str
    deck_title: str
    filename: str
    slide_count: int
    design_theme: str
    created_at: str
    download_url: str
    preview_url: str
