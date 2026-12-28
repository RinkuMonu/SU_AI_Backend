from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

VideoCostMode = Literal["economy", "balanced", "premium"]
SceneGenerationMethod = Literal["ai_video", "image_motion", "promo_graphic", "brand_endcard"]
SceneClassification = Literal["AI_VIDEO", "FFMPEG_ANIMATION", "AI_IMAGE_TO_VIDEO"]
SceneSpeakingCategory = Literal["HUMAN_SPEAKING", "HUMAN_NON_SPEAKING", "NO_HUMAN_NARRATION"]


class VideoIntentBrief(BaseModel):
    """Universal prompt analysis + strict separation of user facts vs creative assumptions."""
    intent_type: str = Field(
        default="promotional_reel",
        description=(
            "One of: product_ad, promotional_offer, service_showcase, festival_celebration, "
            "educational_explainer, brand_storytelling, event_announcement, lifestyle_engagement"
        ),
    )
    industry: str = Field(default="Commercial Business")
    target_audience: str = Field(default="Social media shoppers and local customers")
    emotional_hook: str = Field(default="Visual curiosity and immediate aesthetic appeal")
    visual_style: str = Field(default="Cinematic commercial film")
    color_palette: List[str] = Field(default_factory=lambda: ["#7C3AED", "#1E1B4B", "#F59E0B"])
    user_provided_facts: Dict[str, Any] = Field(default_factory=dict)
    creative_assumptions: List[str] = Field(default_factory=list)
    character_consistency_lock: Optional[str] = None
    product_consistency_lock: Optional[str] = None
    requires_voiceover: bool = True
    requires_music: bool = True
    requires_ai_video: bool = True
    is_influencer_ad: bool = False
    target_ai_seconds: int = 12
    target_ffmpeg_seconds: int = 8


class PlannedSceneSpec(BaseModel):
    """Detailed cinematographic and hybrid production spec for a single scene."""
    scene_number: int = 1
    duration_seconds: int = 4
    narrative_role: str = "story"  # hook | story | showcase | engagement | ending
    scene_classification: SceneClassification = "FFMPEG_ANIMATION"
    generation_method: SceneGenerationMethod = "image_motion"
    speaking_category: SceneSpeakingCategory = "NO_HUMAN_NARRATION"
    has_human_character: bool = False
    should_speak: bool = False
    lipsync_required: bool = False
    use_product_reference_for_video: bool = False
    visual: str = ""
    camera_movement: str = "push_in"
    subject_movement: str = ""
    environment: str = ""
    lighting: str = "natural commercial studio lighting"
    composition: str = "centered subject with clean top and bottom text-safe breathing room"
    product_placement: str = ""
    on_screen_text: str = ""
    voiceover: str = ""
    tts_text: Optional[str] = None
    speaker_id: str = "narrator"  # e.g., char_1, char_2, narrator
    speaker_name: Optional[str] = "Storyteller"
    speaker_role: Literal["character", "narrator"] = "narrator"
    speaker_gender: Literal["female", "male", "neutral"] = "female"
    voice_style: str = "warm_storyteller"
    audio_cue: str = ""
    transition: str = "crossfade"  # crossfade | fade | flash | slide
    ai_video_prompt: Optional[str] = None
    image_prompt: Optional[str] = None
    negative_prompt: Optional[str] = None


class VideoProductionPlan(BaseModel):
    """Full end-to-end director plan governing Hybrid AI + FFmpeg generation."""
    brief: VideoIntentBrief = Field(default_factory=VideoIntentBrief)
    cost_mode: VideoCostMode = "balanced"
    total_duration: int = 15
    aspect_ratio: str = "9:16"
    title: str = "AI Video Reel"
    hook: str = ""
    hook_headline: str = ""
    hook_highlight: str = ""
    cta: str = ""
    caption: str = ""
    hashtags: List[str] = Field(default_factory=list)
    trending_audio: str = "Upbeat Modern Beat"
    creator_name: str = "@dhandagrow"
    scenes: List[PlannedSceneSpec] = Field(default_factory=list)
    master_ai_video_prompt: str = ""
    negative_constraints: str = (
        "blurry, distorted anatomy, morphing product labels, extra fingers, "
        "random text overlays, watermark, low resolution, flicker"
    )
