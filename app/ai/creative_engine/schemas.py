from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field, field_validator


class CreativeIntent(BaseModel):
    """Stage 1: Detected user creative objective across any post type (not limited to products)."""
    intent_type: str = Field(
        default="social_post",
        description=(
            "One of: product_advertisement, promotional_offer, service_promotion, "
            "festival_greeting, educational_infographic, quote_inspiration, "
            "announcement_event, brand_storytelling, lifestyle_engagement"
        ),
    )
    subject_kind: str = Field(
        default="general_topic",
        description=(
            "One of: physical_product, service, festival_cultural, "
            "educational_concept, quote_typography, event_announcement, lifestyle_scene"
        ),
    )
    primary_goal: str = Field(default="engage_audience")
    needs_on_image_text: bool = Field(default=True)
    is_commercial_ad: bool = Field(default=False)
    output_language: str = Field(default="English")


class ExtractedFacts(BaseModel):
    """Stage 2A: Strictly user-provided details that must never be dropped or altered."""
    topic_or_product: Optional[str] = None
    brand_name: Optional[str] = None
    price: Optional[str] = None
    offer_or_discount: Optional[str] = None
    key_features: List[str] = Field(default_factory=list)
    explicit_visual_requests: List[str] = Field(default_factory=list)
    occasion_or_theme: Optional[str] = None
    event_date_or_location: Optional[str] = None
    target_audience: Optional[str] = None
    reference_subject: Optional[str] = None
    reference_traits: Optional[str] = None

    @field_validator("reference_subject", "reference_traits", mode="before")
    @classmethod
    def _coerce_list_to_str(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, (list, tuple)):
            parts = [str(item).strip() for item in v if item is not None and str(item).strip()]
            return ", ".join(parts) if parts else None
        if isinstance(v, dict):
            parts = [f"{k}: {val}".strip() for k, val in v.items() if val is not None and str(val).strip()]
            return ", ".join(parts) if parts else None
        text = str(v).strip()
        return text or None


class AiAssumptions(BaseModel):
    """Stage 2B: Creative additions inferred by AI where the user left details open."""
    fictional_brand_name: Optional[str] = None
    inferred_occasion_or_setting: Optional[str] = None
    creative_additions: List[str] = Field(default_factory=list)
    assumptions_note: Optional[str] = None


class SubjectIntelligence(BaseModel):
    """Stage 3: Niche/category positioning and claim-safe marketing angles."""
    category: str = Field(default="General Social Media")
    emotional_hook: str = Field(default="Visual clarity, authenticity, and immediate scroll-stopping appeal")
    selling_or_value_points: List[str] = Field(default_factory=list)
    claim_safety_notes: List[str] = Field(default_factory=list)


class CreativeAnalysisResult(BaseModel):
    """Combined output of Stages 1-3."""
    intent: CreativeIntent = Field(default_factory=CreativeIntent)
    user_provided: ExtractedFacts = Field(default_factory=ExtractedFacts)
    ai_assumptions: AiAssumptions = Field(default_factory=AiAssumptions)
    intelligence: SubjectIntelligence = Field(default_factory=SubjectIntelligence)


class OnImageCopy(BaseModel):
    """Concise text elements allowed directly inside the rendered graphic."""
    include_text: bool = Field(default=False)
    headline: Optional[str] = None
    price_or_badge: Optional[str] = None
    cta_pill: Optional[str] = None


class CreativeDirectionPlan(BaseModel):
    """Stage 4: Art direction, visual design system, and social copy."""
    visual_medium: str = Field(default="commercial editorial studio photography")
    color_palette: List[str] = Field(default_factory=list)
    background_and_setting: str = Field(default="clean studio backdrop with soft natural depth")
    composition_layout: str = Field(default="balanced rule-of-thirds composition with clean breathing room")
    lighting_and_mood: str = Field(default="crisp commercial key light with subtle rim highlights")
    typography_style: str = Field(default="bold modern sans-serif with clean high-contrast hierarchy")
    visual_elements: List[str] = Field(default_factory=list)
    on_image_copy: OnImageCopy = Field(default_factory=OnImageCopy)

    # Social post copy
    headline: str = Field(default="Crafted to Stand Out")
    caption: str = Field(default="")
    call_to_action: str = Field(default="")
    hashtags: List[str] = Field(default_factory=list)
    primary_text: Optional[str] = None
    description: Optional[str] = None
    creative_direction_summary: str = Field(default="")


class EngineeredPrompt(BaseModel):
    """Stage 5: Compiled image generation specification."""
    image_prompt: str
    recommended_quality: str = Field(default="low")
    has_text_overlay: bool = Field(default=False)
    has_reference_images: bool = Field(default=False)


class QualityEvaluation(BaseModel):
    """Stage 6: Multimodal Vision audit of the generated image."""
    evaluated: bool = Field(default=False)
    score: int = Field(default=85, ge=0, le=100)
    passed: bool = Field(default=True)
    matches_user_intent: bool = Field(default=True)
    text_legible: bool = Field(default=True)
    verified_elements: List[str] = Field(default_factory=list)
    missing_or_wrong_elements: List[str] = Field(default_factory=list)
    visual_issues: List[str] = Field(default_factory=list)
    refinement_instruction: Optional[str] = None
    retried: bool = Field(default=False)


class CreativeBrief(BaseModel):
    """Full transparent summary persisted with the post and optionally shown in UI."""
    intent_type: str
    subject_kind: str
    category: str
    output_language: str
    user_provided: Dict[str, Any] = Field(default_factory=dict)
    ai_assumptions: Dict[str, Any] = Field(default_factory=dict)
    selling_or_value_points: List[str] = Field(default_factory=list)
    color_palette: List[str] = Field(default_factory=list)
    visual_medium: str = ""
    lighting_and_mood: str = ""
    composition_layout: str = ""
    on_image_copy: Dict[str, Any] = Field(default_factory=dict)
    creative_direction_summary: str = ""
