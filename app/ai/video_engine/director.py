import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from app.ai.factory import AIProviderFactory
from app.ai.prompts.language_utils import detect_prompt_language
from app.ai.video_engine.schemas import (
    PlannedSceneSpec,
    VideoCostMode,
    VideoIntentBrief,
    VideoProductionPlan,
)

_log = logging.getLogger(__name__)

_DIRECTOR_SYSTEM_PROMPT = """You are DhandhaGrow AI's Chief Video Director, Creative Strategist & AI Filmmaker.
Your mission: produce a 100% PURE AI-GENERATED COMMERCIAL VIDEO — EVERY scene in the reel MUST be genuine AI-generated moving video (`AI_VIDEO` or `AI_IMAGE_TO_VIDEO`).

NON-NEGOTIABLE PRODUCTION RULES:
1. 100% AI-GENERATED VIDEO (NO HYBRID SLIDESHOWS):
   - EVERY scene MUST have `generation_method="ai_video"`.
   - NEVER use `FFMPEG_ANIMATION`, `image_motion`, `promo_graphic`, or `brand_endcard` scenes.
   - FFmpeg is used ONLY for final stitching, crisp 1080x1920 scaling, Edge TTS audio/BGM mixing, and overlaying the user's Brand Name & Logo (NO burned-in subtitles or captions).
   - Every scene's `duration_seconds` MUST be between 4 and 10 seconds, and the scenes MUST sum EXACTLY to `total_duration`.

2. EXPLICIT SCENE CLASSIFICATION & CINEMATIC PROMPT CRAFT (GEMINI OMNI FLASH 1.2):
   - `AI_VIDEO` (`generation_method="ai_video"`, `use_product_reference_for_video=false`): Mandatory for influencers, models, human presenters, people speaking on camera, walking in a showroom/store, lifestyle interactions, and cinematic storytelling. Do NOT feed a static shoe/product photo as the seed frame for an influencer scene!
   - `AI_IMAGE_TO_VIDEO` (`generation_method="ai_video"`, `use_product_reference_for_video=true`): Use when generating real AI video motion directly from the user's uploaded or brand-pinned image(s) (e.g., bringing their pinned product or brand photo to life in cinematic motion).
   - For EVERY `ai_video_prompt`: write ONE continuous coherent 4-10s shot (no sudden jump cuts), specify concrete camera motion (smooth gimbal tracking, slow push-in, gentle orbit), natural lighting, clear subject action, realistic textures, and explicitly forbid embedded text/subtitles/watermarks.

3. BRAND KIT & IDENTITY INTEGRATION:
   - Whenever Brand Kit / `brand_name` is provided, naturally feature the Brand Name in the opening hook, spoken dialogue/narration, on-screen text, and closing CTA so the video feels bespoke to that exact brand.

4. INFLUENCER & CHARACTER CONSISTENCY:
   - When the user asks for an influencer, presenter, or store/brand promotion involving people, at least one `AI_VIDEO` influencer scene is MANDATORY.
   - Define `character_consistency_lock` (exact age, face look, hair, outfit, styling) and echo it in EVERY `AI_VIDEO` human prompt so the same character appears across scenes.
   - Stage believable fictional promotional settings unless real footage/store address was explicitly provided.

5. STRICT ANTI-HALLUCINATION RULE (NEVER INVENT BUSINESS FACTS):
   - Put verified facts from user/DB/Brand Kit in `user_provided_facts`.
   - Put creative choices (fictional influencer, modern boutique lighting, camera style) in `creative_assumptions`.
   - NEVER invent unverified prices, currency figures, % discounts, street addresses, phone numbers, certifications, or customer reviews.

6. USER SETTING & ACTION OVERRIDE (CRITICAL):
   - If `User Prompt / Instruction` mentions a specific setting, action, or mood (e.g., "mart", "supermarket", "mall", "shoppers/influencers buying products", "gym", "office", "street market"), EVERY scene MUST take place in THAT requested setting — DO NOT force a conflicting Brand Kit `business_category` (e.g., "salon")! Blend only Brand Name & natural atmosphere smoothly.
   - Make the creative direction visually impressive, high-energy, scroll-stopping, and benefit-focused while staying 100% truthful to user facts.
   - NEVER include `#HEX` color codes (like `#BE32FF`), font names, pixel sizes, or prompt metadata inside `ai_video_prompt` or `master_ai_video_prompt` — AI video generators render raw hex strings as ugly text on screen!

7. MULTI-CHARACTER DIALOGUE VOICES vs FEMALE NARRATOR:
   - Assign `speaker_id`, `speaker_name`, `speaker_role` ("character" | "narrator"), `speaker_gender` ("female" | "male"), and `voice_style` on EVERY scene.
   - WHEN CHARACTERS / INFLUENCERS APPEAR: Write first-person spoken dialogue (`voiceover`) as the characters themselves talking — NEVER a third-person documentary narrator, and NEVER put character name labels like "Riya:" or "Aarav:" inside `voiceover` or `tts_text`! Give each character scene a SINGLE speaker with contrasting `speaker_id` & `speaker_gender` (`char_1` female, `char_2` male).
   - WHEN NO CHARACTERS APPEAR (product showcase / brand image reel / pure story): Use `speaker_role="narrator"`, `speaker_id="storyteller"`, `speaker_gender="female"`, `voice_style="warm_storyteller"` so an automatic professional FEMALE EdgeTTS narrator promotes the brand.
   - `tts_text` PRONUNCIATION FIELD: When `Spoken Language` is Hinglish or Hindi, also output `tts_text` for each scene written in **natural Devanagari Hindi mixed with original English/Brand words**. Keep pure English `tts_text` identical to `voiceover`.
   - STRICT SCENE TIMING (ZERO CUTOFF, FULL REEL COVERAGE): When `Voiceover Enabled=true`, EVERY SINGLE SCENE (Scene 1 through the final scene) MUST have non-empty spoken `voiceover` and `tts_text` — NEVER leave trailing scenes empty AND NEVER overwrite a scene! Keep EACH scene strictly within **2.0 to 2.2 spoken words per second** (e.g., a 5s scene = 9-11 words MAX, 6s scene = 11-13 words MAX, 8s scene = 16-18 words MAX) so every sentence finishes cleanly with natural breathing room before the next scene cut. Empty strings only if narration is disabled.
   - Keep `ai_video_prompt` detailed English visual/cinematic direction with ZERO random embedded text or hex color codes.

Return ONLY valid JSON matching the requested schema."""


_HEX_COLOR_PATTERN = re.compile(r"#(?:[0-9A-Fa-f]{3,8})\b")


def _strip_hex_codes(text: Optional[str]) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"Theme:\s*#[0-9A-Fa-f\-]+(?:\s*\|\s*)?", "", str(text), flags=re.IGNORECASE)
    cleaned = _HEX_COLOR_PATTERN.sub("", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" |,-")
    return cleaned


def _trim_voiceover_to_budget(text: Optional[str], max_words: int) -> str:
    """Caps voiceover length cleanly at sentence/clause boundaries so EdgeTTS never cuts off mid-sentence."""
    raw = (text or "").strip()
    if not raw or max_words <= 0:
        return raw
    words = raw.split()
    if len(words) <= max_words:
        return raw
    clauses = [c.strip() for c in re.split(r"(?<=[.!?।,])\s+", raw) if c.strip()]
    kept: List[str] = []
    wc = 0
    for cl in clauses:
        cl_w = len(cl.split())
        if wc + cl_w <= max_words or not kept:
            kept.append(cl)
            wc += cl_w
        else:
            break
    joined = " ".join(kept).strip()
    if len(joined.split()) <= max_words:
        return joined.rstrip(",") + ("." if joined[-1] not in ".!?।" else "")
    trimmed = " ".join(words[:max_words]).rstrip(",;:-—")
    if trimmed and trimmed[-1] not in ".!?।":
        trimmed += "."
    return trimmed


_FABRICATED_CLAIM_PATTERNS = (
    re.compile(r"(?:₹|\$|rs\.?)\s*\d+", re.IGNORECASE),
    re.compile(r"\b\d{1,3}\s*%\s*off\b", re.IGNORECASE),
    re.compile(r"\+?\d[\d\s\-]{8,14}\d"),
)

_INFLUENCER_PATTERN = re.compile(
    r"\b(influenc\w*|influc\w*|influnc\w*|presenter\w*|model\w*|creator\w*|host\w*|"
    r"anchor|spokesperson|actor\w*|actress\w*|character\w*|human|"
    r"person|people|someone|man|woman|boy|girl|lady|friend\w*|dost|couple|customer\w*|team|"
    r"talking|speaking|walking|holding|wearing|trying|unboxing|reviewing|entering|"
    r"showroom|shooroom|store\s*visit|shop\s*visit|vlog|ugc)\b",
    re.IGNORECASE,
)

_MULTI_CHARACTER_PATTERN = re.compile(
    r"\b(kuch|two|three|couple|friends|dost|duo|group|team|people|customers|both|"
    r"influencers|presenters|models|creators|characters|actors|girls|boys)\b",
    re.IGNORECASE,
)

_EXPLICIT_MALE_PATTERN = re.compile(
    r"\b(man|men|male|boy|boys|ladka|ladke|bhai|bhaiya|sir|mr|groom|dulha|gents|menswear|handsome)\b",
    re.IGNORECASE,
)

_EXPLICIT_FEMALE_PATTERN = re.compile(
    r"\b(woman|women|female|girl|girls|ladki|ladkiyan|lady|ladies|miss|mrs|maam|bride|dulhan|"
    r"saree|lehenga|kurti|bridal|makeup|lipstick|womenswear|she|her)\b",
    re.IGNORECASE,
)


def _detect_requested_gender(raw_prompt: str, prod_name: str = "", prod_cat: str = "") -> Optional[str]:
    """Detects explicit male/female subject cue from prompt or category."""
    txt = " ".join(x for x in [raw_prompt, prod_name, prod_cat] if x)
    has_m = bool(_EXPLICIT_MALE_PATTERN.search(txt))
    has_f = bool(_EXPLICIT_FEMALE_PATTERN.search(txt))
    if has_m and not has_f:
        return "male"
    if has_f and not has_m:
        return "female"
    return None

_AI_MANDATE_PATTERN = re.compile(
    r"\b(demo|demonstrat|lifestyle|story|cinematic|commercial|ad|advertisement|promo|"
    r"promotional|reel|shop|showroom|boutique|salon|restaurant|cafe|real\s*estate|walkthrough)\b",
    re.IGNORECASE,
)

_NO_HUMAN_PATTERN = re.compile(
    r"\b(without\s+any\s+human\w*|no\s+human\w*|without\s+human\w*|no\s+character\w*|"
    r"without\s+character\w*|product[\s\-]+only|only\s+product|no\s+people|no\s+person)\b",
    re.IGNORECASE,
)

_SILENT_REEL_PATTERN = re.compile(
    r"\b(without\s+narration|no\s+narration|no\s+voiceover|no\s+voice|without\s+voice|"
    r"silent\s+reel|silent\s+cinematic|music\s+only|only\s+music|bgm\s+only|sound\s+effects\s+only)\b",
    re.IGNORECASE,
)


def is_silent_prompt(raw_prompt: str) -> bool:
    return bool(raw_prompt and _SILENT_REEL_PATTERN.search(raw_prompt))


def is_no_human_prompt(raw_prompt: str) -> bool:
    return bool(raw_prompt and _NO_HUMAN_PATTERN.search(raw_prompt))


def _filter_unverified_claims(text: str, allowed_source_text: str) -> str:
    """Strips fabricated prices/discounts/phones AND any 'Name:' dialogue prefixes from spoken lines."""
    if not text:
        return text
    src_low = (allowed_source_text or "").lower()
    cleaned = re.sub(r"(?:^|\s)[A-Z][a-zA-Z]{1,18}:\s*", " ", text)
    for pat in _FABRICATED_CLAIM_PATTERNS:
        for match in pat.findall(cleaned):
            if match.lower().strip() not in src_low:
                cleaned = cleaned.replace(match, "").strip()
    return re.sub(r"\s{2,}", " ", cleaned).strip(" ,.-")


def detect_ai_video_mandate(
    *,
    raw_prompt: str,
    prod_name: str,
    prod_cat: str,
    prod_desc: str,
    objective: str,
    target_dur: int,
    cost_mode: VideoCostMode,
) -> Tuple[bool, bool, int, int, int]:
    """
    Full-AI Video Mode:
      (is_influencer_ad, requires_ai_video=True, max_ai_scenes, target_ai_seconds=target_dur, target_ffmpeg_seconds=0)
    Every scene (4..10s per clip) is AI-generated so 100% of video footage is AI-generated.
    """
    combined = " ".join(x for x in [raw_prompt, prod_name, prod_cat, prod_desc, objective] if x)
    no_human_forced = is_no_human_prompt(raw_prompt)
    is_influencer_ad = False if no_human_forced else bool(_INFLUENCER_PATTERN.search(combined))

    if target_dur <= 15:
        max_ai = 1
    elif target_dur <= 20:
        max_ai = 2 if target_dur <= 16 else 3
    elif target_dur <= 30:
        max_ai = 3
    elif target_dur <= 45:
        max_ai = 5
    else:
        max_ai = 6

    return is_influencer_ad, True, max_ai, target_dur, 0


class VideoDirector:
    """Generates a complete VideoIntentBrief + Scene-by-Scene True Hybrid Production Plan."""

    async def create_production_plan(
        self,
        *,
        product: Dict[str, Any],
        brand: Optional[Dict[str, Any]],
        objective: str,
        platform: str,
        duration: int,
        language: str,
        tone: str,
        offer: Optional[str] = None,
        additional_instruction: Optional[str] = None,
        generation_mode: str = "product",
        festival_theme: str = "none",
        use_brand_kit: bool = False,
        aspect_ratio: str = "9:16",
        cost_mode: VideoCostMode = "balanced",
        has_uploaded_images: bool = False,
        uploaded_image_count: int = 0,
        voiceover_enabled: bool = True,
        music_enabled: bool = True,
    ) -> VideoProductionPlan:
        ai = AIProviderFactory.get_provider(preferred="openai", tier="fast")

        raw_user_prompt = (
            additional_instruction
            or product.get("prompt")
            or product.get("custom_prompt")
            or ""
        ).strip()
        if is_silent_prompt(raw_user_prompt):
            voiceover_enabled = False
        no_human_forced = is_no_human_prompt(raw_user_prompt)
        effective_lang = detect_prompt_language(raw_user_prompt, explicit_language=language)
        if not effective_lang or effective_lang.lower() == "auto":
            effective_lang = language or "Hinglish"

        target_dur = max(5, int(duration or 15))
        brand = brand or {}
        has_bk = use_brand_kit and bool(brand and any(brand.values()))
        brand_name = (brand.get("brand_name") or brand.get("business_name")) if has_bk else (product.get("name") or "")
        prod_name = product.get("name") or brand_name or "Featured Subject"
        prod_price = product.get("price")
        prod_desc = product.get("description") or brand.get("business_description") or ""
        prod_cat = product.get("category") or brand.get("business_category") or ""

        is_influencer_ad, requires_ai_video, max_ai_scenes, target_ai_s, target_ff_s = detect_ai_video_mandate(
            raw_prompt=raw_user_prompt,
            prod_name=prod_name,
            prod_cat=prod_cat,
            prod_desc=prod_desc,
            objective=objective,
            target_dur=target_dur,
            cost_mode=cost_mode,
        )
        rec_scenes = max_ai_scenes

        vo_word_budget = 0 if not voiceover_enabled else max(14, int(round(target_dur * 2.15)))
        allowed_facts_text = " ".join(
            str(x) for x in [
                raw_user_prompt, prod_name, prod_desc, prod_price, offer,
                brand.get("business_name"), brand.get("brand_name"), brand.get("tagline"),
            ] if x
        )

        ar = (aspect_ratio or "9:16").strip()
        ar_desc = {
            "9:16": "9:16 vertical 1080x1920 social reel",
            "1:1": "1:1 square 1080x1080 video",
            "16:9": "16:9 widescreen 1920x1080 video",
            "4:5": "4:5 vertical 1080x1350 video",
        }.get(ar, "9:16 vertical 1080x1920 social reel")

        brand_ctx = {}
        if has_bk:
            clean_style = _strip_hex_codes(brand.get("visual_style") or brand.get("social_style"))
            brand_ctx = {
                k: v for k, v in {
                    "brand_name": brand.get("brand_name") or brand.get("business_name"),
                    "tagline": brand.get("tagline"),
                    "tone": brand.get("brand_voice") or brand.get("tone"),
                    "style": clean_style or None,
                }.items() if v
            }

        hybrid_directive = (
            f"100% AI VIDEO REQUIREMENT: Plan {rec_scenes} scenes ALL with generation_method='ai_video' "
            f"(scene_classification='AI_VIDEO' or 'AI_IMAGE_TO_VIDEO') summing EXACTLY to {target_dur}s (4-10s each). "
            "Do NOT use image_motion, promo_graphic, brand_endcard, or FFMPEG_ANIMATION."
        )
        from app.ai.video_engine.lipsync import LipSyncEngine
        has_lipsync_api = bool(LipSyncEngine().get_active_provider())
        presenter_motion_hint = (
            "Frame the presenter clearly facing camera in a well-lit chest-up/medium shot with unobstructed mouth and natural expressions so AI lip-sync aligns cleanly."
            if has_lipsync_api
            else "Keep presenter motion natural (confident smile, holding/demonstrating product, expressive gestures, stylish showroom/lifestyle framing) WITHOUT tight mouth close-ups or rapid lip flapping."
        )
        influencer_directive = (
            f"INFLUENCER AD DETECTED: Show a recurring presenter/influencer introducing and demonstrating the product/brand (`scene_classification='AI_VIDEO'`, `use_product_reference_for_video=false`). {presenter_motion_hint} Preserve exact character consistency across human scenes; if uploaded product/brand images exist, animate a product highlight scene with `scene_classification='AI_IMAGE_TO_VIDEO'`, `use_product_reference_for_video=true`."
            if is_influencer_ad
            else (
                "BRAND IMAGE TO AI VIDEO: Uploaded/pinned brand image(s) provided — classify showcase scene(s) as `scene_classification='AI_IMAGE_TO_VIDEO'`, `use_product_reference_for_video=true` so the AI video model directly animates the user's real brand/product photo in cinematic motion."
                if has_uploaded_images
                else "PURE AI VIDEO STORYTELLING: Generate ALL scenes with `scene_classification='AI_VIDEO'` showcasing realistic motion, lighting, and commercial storytelling."
            )
        )

        is_multi_character = bool(_MULTI_CHARACTER_PATTERN.search(raw_user_prompt))
        requested_gender = _detect_requested_gender(raw_user_prompt, prod_name, prod_cat)
        voice_directive = (
            "SILENT REEL MODE: Voiceover & dialogue are DISABLED. Set voiceover='' and tts_text='' on EVERY scene; set should_speak=false, lipsync_required=false, speaking_category='HUMAN_NON_SPEAKING' (if human) or 'NO_HUMAN_NARRATION' (if product-only). Rely on visuals + background music & sound effects only."
            if not voiceover_enabled
            else (
                "PRODUCT-ONLY / NO-HUMAN MODE: User explicitly requested NO human characters. Do NOT include humans in any visual or ai_video_prompt! Set has_human_character=false, should_speak=false, lipsync_required=false, speaking_category='NO_HUMAN_NARRATION', speaker_role='narrator', speaker_id='storyteller', speaker_gender='female' so an automatic professional FEMALE EdgeTTS voiceover narrates the showcase."
                if no_human_forced
                else (
                    "MULTI-CHARACTER DIALOGUE MODE: Multiple characters/influencers appear! Set speaking_category='HUMAN_SPEAKING', has_human_character=true, should_speak=true, lipsync_required=true on character AI_VIDEO scenes, and assign DIFFERENT `speaker_id`s (`char_1` female, `char_2` male) with contrasting voices! Product-only B-roll/endcard scenes use speaking_category='NO_HUMAN_NARRATION' with automatic Female narrator (`speaker_gender='female'`). Never overlap character dialogue and narrator in the same scene!"
                    if (is_influencer_ad and is_multi_character)
                    else (
                        f"CHARACTER PRESENTER VOICE MODE: Human presenter speaks on camera (`speaking_category='HUMAN_SPEAKING'`, `has_human_character=true`, `should_speak=true`, `lipsync_required=true`, `speaker_role='character'`, `speaker_id='char_1'`, `speaker_gender='{requested_gender or 'female'}'`), and describe a {'young Indian man (male)' if requested_gender == 'male' else 'young Indian woman (female)' if requested_gender == 'female' else 'matching male/female'} presenter inside `ai_video_prompt`."
                        if is_influencer_ad
                        else "NO-HUMAN-CHARACTER STORYTELLER MODE: Product/business showcase without unnecessary human characters (`has_human_character=false`, `speaking_category='NO_HUMAN_NARRATION'`, `speaker_role='narrator'`, `speaker_id='storyteller'`, `speaker_gender='female'`, `voice_style='warm_storyteller'`) so an automatic professional FEMALE EdgeTTS narrator promotes the brand."
                    )
                )
            )
        )

        planner_prompt = f"""Plan a complete {target_dur}-second TRUE HYBRID commercial reel for DhandhaGrow AI.

USER & BUSINESS INPUTS:
- User Prompt / Instruction: "{raw_user_prompt}"
- Product / Subject Name: "{prod_name}"
- Category Hint: "{prod_cat or '(infer dynamically)'}"
- Description: "{prod_desc}"
- Provided Price: {json.dumps(prod_price) if prod_price is not None else "None (DO NOT invent any price!)"}
- Provided Promotional Offer: {json.dumps(offer) if offer else "None (DO NOT invent any discount or offer!)"}
- Brand Kit: {json.dumps(brand_ctx, ensure_ascii=False) if brand_ctx else "None"}
- Platform & Format: {platform} | {ar_desc}
- Cost Mode: {cost_mode}
- {hybrid_directive}
- {influencer_directive}
- {voice_directive}
- Uploaded / Pinned Images Count: {uploaded_image_count} (if > 0, incorporate the user's real product/brand photos into an `AI_IMAGE_TO_VIDEO` showcase scene with `use_product_reference_for_video=true`! Still keep total scenes STRICTLY = {rec_scenes} — NEVER split into 2s micro-scenes!)
- USER SETTING & CREATIVE RULE: Follow the exact environment/action in `User Prompt / Instruction` (e.g. "mart", "supermarket", "influencers buying together") OVER any conflicting Brand Kit category, and elevate the storytelling with compelling product benefits so the reel feels executive-grade and impressive.
- VOICEOVER PACING RULE: Keep EACH scene's `voiceover` strictly `<= int(duration_seconds * 2.15)` words (e.g. 5s <= 11 words) so sentences finish naturally with ZERO mid-sentence cutoffs. Never output `#HEX` color codes anywhere inside `ai_video_prompt` or `master_ai_video_prompt`.
- Festival Theme: "{festival_theme}"
- Spoken Language: {effective_lang}
- Tone: {tone}
- Voiceover Enabled: {voiceover_enabled} (word budget ~{vo_word_budget} words total; empty strings if false)
- Music Enabled: {music_enabled}
- Target Scenes: {rec_scenes} scenes whose `duration_seconds` MUST sum EXACTLY to {target_dur}.

RETURN STRICT JSON:
{{
  "brief": {{
    "intent_type": "product_ad | promotional_offer | service_showcase | festival_celebration | educational_explainer | brand_storytelling | event_announcement | lifestyle_engagement",
    "industry": "detected niche",
    "target_audience": "specific target viewers",
    "emotional_hook": "core feeling or curiosity driver",
    "visual_style": "coherent film aesthetic & color grading",
    "color_palette": ["#hex1", "#hex2", "#hex3"],
    "user_provided_facts": {{
      "brand_or_shop": "only if provided",
      "product_or_topic": "core product/topic",
      "price": "only if provided else null",
      "offer": "only if provided else null"
    }},
    "creative_assumptions": ["list of fictional presenter/setting/mood additions clearly separated from facts"],
    "character_consistency_lock": "consistent presenter/influencer description across AI scenes (or null if no human)",
    "product_consistency_lock": "exact product appearance/colors/style to preserve across every scene",
    "requires_voiceover": {str(voiceover_enabled).lower()},
    "requires_music": {str(music_enabled).lower()},
    "requires_ai_video": {str(requires_ai_video).lower()},
    "is_influencer_ad": {str(is_influencer_ad).lower()},
    "target_ai_seconds": {target_ai_s},
    "target_ffmpeg_seconds": {target_ff_s}
  }},
  "title": "concise reel title",
  "hook": "scroll-stopping opening hook in {effective_lang}",
  "hook_headline": "2-3 punchy words in {effective_lang}",
  "hook_highlight": "2-4 impactful payoff words in {effective_lang}",
  "cta": "natural closing CTA in {effective_lang} (never invent fake discounts or phone numbers)",
  "caption": "engaging social caption in {effective_lang}",
  "hashtags": ["#tag1", "#tag2", "#tag3", "#tag4", "#tag5"],
  "trending_audio": "recommended music mood",
  "creator_name": "@handle",
  "master_ai_video_prompt": "vivid English visual prompt for the primary AI video hero clip in {ar_desc}, zero random embedded text, no subtitles or captions",
  "negative_constraints": "unrelated products, blurry, distorted faces, morphed labels, watermark, subtitles, captions, burned-in text, lower thirds, gibberish text",
  "scenes": [
    {{
      "scene_number": 1,
      "duration_seconds": 6,
      "narrative_role": "hook | story | showcase | engagement | ending",
      "scene_classification": "AI_VIDEO | FFMPEG_ANIMATION | AI_IMAGE_TO_VIDEO",
      "generation_method": "ai_video | image_motion | promo_graphic | brand_endcard",
      "speaking_category": "HUMAN_SPEAKING | HUMAN_NON_SPEAKING | NO_HUMAN_NARRATION",
      "has_human_character": false,
      "should_speak": false,
      "lipsync_required": false,
      "use_product_reference_for_video": false,
      "visual": "vivid visual description matching story and product/character locks",
      "camera_movement": "push_in | lateral_dolly_right | lateral_dolly_left | macro_scan | pedestal_tilt | pull_out | orbit_arc",
      "subject_movement": "natural body motion, camera look, or product showcase movement",
      "environment": "consistent scene location & background",
      "lighting": "lighting & color mood",
      "composition": "framing & clean text-safe space",
      "product_placement": "how product/brand sits in frame",
      "on_screen_text": "2-4 punchy words in {effective_lang}",
      "voiceover": "natural spoken line in {effective_lang} WITHOUT any 'Name:' prefix (~duration_seconds*2.5 words so EVERY scene speaks smoothly until its end; empty ONLY if Voiceover Enabled=false)",
      "tts_text": "natural Devanagari Hindi + English brand words for clear Indian Neural TTS pronunciation (or clean English if Spoken Language=English)",
      "speaker_id": "char_1 | char_2 | storyteller",
      "speaker_name": "Riya | Aarav | Storyteller",
      "speaker_role": "character | narrator",
      "speaker_gender": "female | male",
      "voice_style": "excited_creator | casual_dialogue | confident_host | warm_storyteller",
      "audio_cue": "music/SFX mood cue for this beat",
      "transition": "crossfade | fade | flash | slide",
      "ai_video_prompt": "detailed English motion prompt for AI video or null",
      "image_prompt": "detailed English visual prompt for image/B-roll generation or null"
    }}
  ]
}}"""

        last_rejection = ""
        for attempt in range(2):
            prompt_to_send = planner_prompt
            if attempt == 1 and last_rejection:
                prompt_to_send = (
                    f"{planner_prompt}\n\nPREVIOUS PLAN REJECTED: {last_rejection}. "
                    f"You MUST plan {max_ai_scenes} pure AI_VIDEO / AI_IMAGE_TO_VIDEO scenes summing to {target_dur}s (no FFMPEG_ANIMATION)."
                )
            try:
                res = await ai.generate_json(
                    prompt=prompt_to_send,
                    system_prompt=_DIRECTOR_SYSTEM_PROMPT,
                    temperature=0.5 if attempt == 0 else 0.35,
                    max_tokens=1500,
                )
                if isinstance(res, dict) and not res.get("error") and isinstance(res.get("scenes"), list) and res["scenes"]:
                    res["cost_mode"] = cost_mode
                    res["total_duration"] = target_dur
                    res["aspect_ratio"] = ar
                    plan = VideoProductionPlan.model_validate(res)

                    ai_scene_cnt = sum(
                        1 for s in plan.scenes
                        if s.scene_classification in ("AI_VIDEO", "AI_IMAGE_TO_VIDEO") or s.generation_method == "ai_video"
                    )
                    if requires_ai_video and ai_scene_cnt == 0:
                        last_rejection = "Plan contained ONLY FFmpeg animations with 0 AI_VIDEO scenes."
                        _log.warning(f"VideoDirector rejected LLM plan (attempt {attempt + 1}): {last_rejection}")
                        continue

                    if is_influencer_ad and not any(
                        s.scene_classification == "AI_VIDEO" for s in plan.scenes
                    ):
                        last_rejection = "Influencer ad requires at least one AI_VIDEO influencer footage scene."
                        _log.warning(f"VideoDirector rejected LLM plan (attempt {attempt + 1}): {last_rejection}")
                        continue

                    return self._enforce_plan_constraints(
                        plan=plan,
                        target_dur=target_dur,
                        max_ai_scenes=max_ai_scenes,
                        requires_ai_video=requires_ai_video,
                        is_influencer_ad=is_influencer_ad,
                        is_multi_character=is_multi_character,
                        requested_gender=requested_gender,
                        no_human_forced=no_human_forced,
                        target_ai_seconds=target_ai_s,
                        target_ffmpeg_seconds=target_ff_s,
                        has_uploaded_images=has_uploaded_images,
                        voiceover_enabled=voiceover_enabled,
                        allowed_facts_text=allowed_facts_text,
                    )
            except Exception as exc:
                _log.warning(f"VideoDirector plan parse attempt {attempt + 1} failed: {exc}")

        return self._build_fallback_plan(
            prod_name=prod_name,
            prod_cat=prod_cat or "Business",
            raw_prompt=raw_user_prompt,
            lang=effective_lang,
            target_dur=target_dur,
            ar=ar,
            cost_mode=cost_mode,
            max_ai_scenes=max_ai_scenes,
            requires_ai_video=requires_ai_video,
            is_influencer_ad=is_influencer_ad,
            is_multi_character=is_multi_character,
            requested_gender=requested_gender,
            no_human_forced=no_human_forced,
            target_ai_seconds=target_ai_s,
            target_ffmpeg_seconds=target_ff_s,
            has_uploaded_images=has_uploaded_images,
            voiceover_enabled=voiceover_enabled,
            music_enabled=music_enabled,
        )

    @staticmethod
    def _enforce_plan_constraints(
        *,
        plan: VideoProductionPlan,
        target_dur: int,
        max_ai_scenes: int,
        requires_ai_video: bool,
        is_influencer_ad: bool,
        is_multi_character: bool = False,
        requested_gender: Optional[str] = None,
        no_human_forced: bool = False,
        target_ai_seconds: int,
        target_ffmpeg_seconds: int,
        has_uploaded_images: bool,
        voiceover_enabled: bool,
        allowed_facts_text: str,
    ) -> VideoProductionPlan:
        """
        Enforces 100% Pure AI Video Production (no FFmpeg-only slideshow scenes):
        1. ALL scenes use generation_method='ai_video' (AI_VIDEO or AI_IMAGE_TO_VIDEO).
        2. Uploaded/pinned brand images drive AI_IMAGE_TO_VIDEO showcase scenes cleanly while human influencer scenes keep AI_VIDEO.
        3. Scene counts & durations fit Runway 4..10s bounds summing EXACTLY to target_dur.
        4. Anti-hallucination filtering + 3 speaking categories + Female narrator default.
        """
        scenes = list(plan.scenes)
        if not scenes:
            scenes = [PlannedSceneSpec(scene_number=1, duration_seconds=min(10, target_dur), generation_method="ai_video", scene_classification="AI_VIDEO")]

        # Ensure enough AI scenes exist so no clip exceeds Runway's 10s maximum
        while len(scenes) * 10 < target_dur:
            clone_idx = len(scenes)
            base_s = scenes[-1]
            extra_vo = (
                f"{plan.cta or plan.title} — discover why customers love {plan.title} today!"
                if voiceover_enabled else ""
            )
            scenes.append(
                PlannedSceneSpec(
                    scene_number=clone_idx + 1,
                    duration_seconds=8,
                    narrative_role="showcase",
                    scene_classification="AI_IMAGE_TO_VIDEO" if has_uploaded_images else "AI_VIDEO",
                    generation_method="ai_video",
                    use_product_reference_for_video=bool(has_uploaded_images),
                    visual=base_s.visual,
                    camera_movement="orbit_arc",
                    on_screen_text=base_s.on_screen_text,
                    voiceover=extra_vo,
                    tts_text=extra_vo,
                    ai_video_prompt=base_s.ai_video_prompt or plan.master_ai_video_prompt or base_s.visual,
                )
            )

        for idx, sc in enumerate(scenes):
            sc.scene_number = idx + 1
            if not voiceover_enabled:
                sc.voiceover = ""
                sc.tts_text = ""
            else:
                sc.voiceover = _filter_unverified_claims(sc.voiceover, allowed_facts_text)
                if sc.tts_text:
                    sc.tts_text = _filter_unverified_claims(sc.tts_text, allowed_facts_text)
                # Prevent silent trailing scenes when voiceover is enabled
                if not (sc.voiceover or "").strip() and sc.speaking_category != "HUMAN_NON_SPEAKING":
                    is_last = idx == len(scenes) - 1
                    fallback_line = (
                        f"{plan.cta or f'Visit {plan.title}'} — experience unmatched quality and style today!"
                        if is_last
                        else f"Every detail of {plan.title} is crafted to stand out and elevate your everyday style."
                    )
                    sc.voiceover = _filter_unverified_claims(fallback_line, allowed_facts_text) or f"Discover {plan.title} today!"
                    sc.tts_text = sc.voiceover
            sc.on_screen_text = _filter_unverified_claims(sc.on_screen_text, allowed_facts_text)

            # Force 100% AI Video on every scene (eliminate hybrid FFmpeg/static slides)
            sc.generation_method = "ai_video"
            scene_text = f"{sc.visual} {sc.subject_movement} {sc.ai_video_prompt or ''}".lower()
            is_human_scene = False if no_human_forced else (is_influencer_ad or bool(_INFLUENCER_PATTERN.search(scene_text)))

            if no_human_forced:
                sc.scene_classification = "AI_IMAGE_TO_VIDEO" if has_uploaded_images else "AI_VIDEO"
                sc.use_product_reference_for_video = bool(has_uploaded_images)
                if sc.ai_video_prompt and "no people" not in sc.ai_video_prompt.lower():
                    sc.ai_video_prompt = f"{sc.ai_video_prompt}, product focus only, no humans, no people"[:900]
            elif has_uploaded_images and not is_human_scene:
                sc.scene_classification = "AI_IMAGE_TO_VIDEO"
                sc.use_product_reference_for_video = True
            elif has_uploaded_images and is_influencer_ad and len(scenes) >= 2 and idx == len(scenes) - 1:
                # Showcase uploaded brand image directly via AI image-to-video in closing scene
                sc.scene_classification = "AI_IMAGE_TO_VIDEO"
                sc.use_product_reference_for_video = True
            elif sc.scene_classification == "AI_IMAGE_TO_VIDEO" and has_uploaded_images and not is_human_scene:
                sc.use_product_reference_for_video = True
            else:
                sc.scene_classification = "AI_VIDEO"
                sc.use_product_reference_for_video = False

            if plan.brief.character_consistency_lock and sc.scene_classification == "AI_VIDEO" and is_human_scene and sc.ai_video_prompt:
                if plan.brief.character_consistency_lock[:24].lower() not in sc.ai_video_prompt.lower():
                    sc.ai_video_prompt = (
                        f"{plan.brief.character_consistency_lock}. {sc.ai_video_prompt}"
                    )[:900]
            if not sc.ai_video_prompt:
                sc.ai_video_prompt = plan.master_ai_video_prompt or sc.visual or f"Cinematic commercial video of {plan.title}"
            sc.ai_video_prompt = _strip_hex_codes(sc.ai_video_prompt)
            if "no subtitles" not in sc.ai_video_prompt.lower() and "no text" not in sc.ai_video_prompt.lower():
                sc.ai_video_prompt = f"{sc.ai_video_prompt.rstrip('.')}, clean frame with no subtitles, no text, no hex codes"[:900]

        # Normalize ALL scene durations cleanly inside [4, 10] summing to exact target_dur
        min_d = 4 if target_dur >= len(scenes) * 4 else max(2, target_dur // len(scenes))
        raw_durs = [max(min_d, min(10, int(sc.duration_seconds or 6))) for sc in scenes]
        total_raw = sum(raw_durs) or len(scenes)
        scaled = [max(min_d, min(10, int(round((d / total_raw) * target_dur)))) for d in raw_durs]
        diff = target_dur - sum(scaled)
        pos = 0
        while diff != 0 and pos < len(scaled) * 15:
            k = pos % len(scaled)
            if diff > 0 and scaled[k] < 10:
                scaled[k] += 1
                diff -= 1
            elif diff < 0 and scaled[k] > min_d:
                scaled[k] -= 1
                diff += 1
            pos += 1
        for sc, dur in zip(scenes, scaled):
            sc.duration_seconds = dur
            if voiceover_enabled and sc.voiceover:
                max_sc_words = max(8, int(round(dur * 2.25)))
                trimmed_vo = _trim_voiceover_to_budget(sc.voiceover, max_sc_words)
                if trimmed_vo != sc.voiceover:
                    sc.voiceover = trimmed_vo
                    if sc.tts_text:
                        sc.tts_text = _trim_voiceover_to_budget(sc.tts_text, max_sc_words)
                elif sc.tts_text:
                    sc.tts_text = _trim_voiceover_to_budget(sc.tts_text, max_sc_words)

        if plan.master_ai_video_prompt:
            plan.master_ai_video_prompt = _strip_hex_codes(plan.master_ai_video_prompt)

        final_ai_s = sum(s.duration_seconds for s in scenes)
        final_ff_s = 0

        # Enforce 3 Scene Speaking Categories + Female Narrator Default on NO_HUMAN_NARRATION
        llm_has_characters = False if no_human_forced else any(
            s.has_human_character or s.speaker_role == "character" or (s.speaker_id and "char" in str(s.speaker_id).lower())
            for s in scenes
        )
        effective_has_characters = (not no_human_forced) and (is_influencer_ad or llm_has_characters)

        if effective_has_characters:
            char_scenes = [s for s in scenes if s.scene_classification == "AI_VIDEO" or s.speaker_role == "character" or s.has_human_character]
            if (is_multi_character or len({s.speaker_id for s in char_scenes if s.speaker_id}) >= 2) and len(char_scenes) >= 2:
                distinct_ids = {s.speaker_id for s in char_scenes if s.speaker_id and s.speaker_id not in ("narrator", "storyteller")}
                if len(distinct_ids) < 2:
                    for c_i, cs in enumerate(char_scenes):
                        cs.speaker_role = "character"
                        cs.speaker_id = f"char_{c_i + 1}"
                        cs.speaker_gender = requested_gender or ("female" if c_i % 2 == 0 else "male")
                        cs.speaker_name = "Aarav" if cs.speaker_gender == "male" else "Riya"
                        cs.voice_style = "excited_creator" if c_i % 2 == 0 else "confident_host"
            for sc in scenes:
                # Guarantee at least 1 scene stays AI_VIDEO when human influencer is requested; AI_IMAGE_TO_VIDEO only for product shots
                if sc.scene_classification == "AI_VIDEO":
                    sc.has_human_character = True
                    if not sc.speaker_id or sc.speaker_id in ("narrator", "storyteller"):
                        sc.speaker_role = "character"
                        sc.speaker_id = "char_1"
                        if requested_gender:
                            sc.speaker_gender = requested_gender
                        sc.voice_style = sc.voice_style if sc.voice_style != "warm_storyteller" else "excited_creator"
                    elif requested_gender and not is_multi_character and sc.speaker_role == "character":
                        sc.speaker_gender = requested_gender

                    if voiceover_enabled and sc.voiceover and sc.speaking_category != "HUMAN_NON_SPEAKING":
                        sc.speaking_category = "HUMAN_SPEAKING"
                        sc.should_speak = True
                        sc.lipsync_required = True
                    else:
                        sc.speaking_category = "HUMAN_NON_SPEAKING"
                        sc.should_speak = False
                        sc.lipsync_required = False
                        if not voiceover_enabled:
                            sc.voiceover = ""
                            sc.tts_text = ""

                    if sc.ai_video_prompt:
                        has_gender_word = bool(re.search(r"\b(man|woman|male|female|boy|girl|lady|gentleman)\b", sc.ai_video_prompt, re.IGNORECASE))
                        if not has_gender_word:
                            gender_lead = "Solo young Indian man (male presenter)" if sc.speaker_gender == "male" else "Solo young Indian woman (female presenter)"
                            sc.ai_video_prompt = f"{gender_lead}: {sc.ai_video_prompt}"[:900]
                else:
                    # Uploaded brand/product image animated via AI_IMAGE_TO_VIDEO -> Female narrator
                    sc.has_human_character = False
                    sc.should_speak = False
                    sc.lipsync_required = False
                    sc.speaking_category = "NO_HUMAN_NARRATION"
                    sc.speaker_role = "narrator"
                    sc.speaker_id = "storyteller"
                    sc.speaker_gender = "female"
                    sc.speaker_name = "Narrator"
                    sc.voice_style = "warm_storyteller"
        else:
            # Rule 1C: NO human characters in reel -> automatic Female EdgeTTS narrator (or silent if voiceover disabled)
            for sc in scenes:
                sc.has_human_character = False
                sc.should_speak = False
                sc.lipsync_required = False
                sc.speaking_category = "NO_HUMAN_NARRATION"
                sc.speaker_role = "narrator"
                sc.speaker_id = "storyteller"
                sc.speaker_name = "Narrator"
                sc.speaker_gender = "female"
                sc.voice_style = "warm_storyteller"
                if sc.ai_video_prompt and "no humans" not in sc.ai_video_prompt.lower():
                    sc.ai_video_prompt = f"{sc.ai_video_prompt}, product showcase only, no humans"[:900]

        plan.scenes = scenes
        plan.total_duration = sum(s.duration_seconds for s in scenes)
        plan.brief.requires_ai_video = requires_ai_video
        plan.brief.is_influencer_ad = is_influencer_ad or plan.brief.is_influencer_ad
        plan.brief.target_ai_seconds = final_ai_s
        plan.brief.target_ffmpeg_seconds = final_ff_s
        plan.cta = _filter_unverified_claims(plan.cta, allowed_facts_text) or plan.cta
        plan.caption = _filter_unverified_claims(plan.caption, allowed_facts_text) or plan.caption
        return plan

    @staticmethod
    def _build_fallback_plan(
        *,
        prod_name: str,
        prod_cat: str,
        raw_prompt: str,
        lang: str,
        target_dur: int,
        ar: str,
        cost_mode: VideoCostMode,
        max_ai_scenes: int,
        requires_ai_video: bool,
        is_influencer_ad: bool,
        is_multi_character: bool = False,
        requested_gender: Optional[str] = None,
        no_human_forced: bool = False,
        target_ai_seconds: int,
        target_ffmpeg_seconds: int,
        has_uploaded_images: bool,
        voiceover_enabled: bool,
        music_enabled: bool,
    ) -> VideoProductionPlan:
        subject = raw_prompt or prod_name
        char_lock = (
            f"Friendly stylish young Indian content creator wearing smart casual attire matching {prod_name} commercial shoot"
            if is_influencer_ad
            else None
        )

        # Fallback 100% Pure AI Video Plan (2-6 AI_VIDEO / AI_IMAGE_TO_VIDEO scenes summing to target_dur)
        num_clips = max(1, max_ai_scenes)
        base_d = target_dur // num_clips
        rem_d = target_dur % num_clips
        durations = [min(10, max(4, base_d + (1 if k < rem_d else 0))) for k in range(num_clips)]

        scenes: List[PlannedSceneSpec] = []
        for k, sc_dur in enumerate(durations):
            use_img_ref = bool(has_uploaded_images and (not is_influencer_ad or (num_clips >= 2 and k == num_clips - 1)))
            sc_class = "AI_IMAGE_TO_VIDEO" if use_img_ref else "AI_VIDEO"
            if is_influencer_ad and not use_img_ref:
                sp_cat = "HUMAN_SPEAKING" if voiceover_enabled else "HUMAN_NON_SPEAKING"
                sp_role = "character"
                sp_id = f"char_{(k % 2) + 1}" if is_multi_character else "char_1"
                sp_gen = requested_gender or ("female" if k % 2 == 0 else "male")
                sp_name = "Aarav" if sp_gen == "male" else "Riya"
                vo_line = (
                    f"Guys, {prod_name} ka yeh naya collection zaroor dekho, kyunki iska look aur comfort dono sabse alag hai!"
                    if k == 0 else f"{prod_name} mein milega aapko behtareen design aur trusted quality — aaj hi visit karein aur apna style upgrade karein!"
                ) if voiceover_enabled else ""
                tts_line = (
                    f"Guys, {prod_name} का यह नया collection ज़रूर देखो, क्योंकि इसका look और comfort दोनों सबसे अलग है!"
                    if k == 0 else f"{prod_name} में मिलेगा आपको बेहतरीन design और trusted quality — आज ही visit करें और अपना style upgrade करें!"
                ) if voiceover_enabled else ""
            else:
                sp_cat = "NO_HUMAN_NARRATION"
                sp_role = "narrator"
                sp_id = "storyteller"
                sp_gen = "female"
                sp_name = "Narrator"
                vo_line = (
                    f"Discover {prod_name} — crafted with standout quality, modern design, and everyday comfort for you."
                    if k == 0 else f"Every detail of {prod_name} brings lasting style — explore the collection and experience {prod_name} today!"
                ) if voiceover_enabled else ""
                tts_line = vo_line

            scenes.append(
                PlannedSceneSpec(
                    scene_number=k + 1,
                    duration_seconds=sc_dur,
                    narrative_role=("hook" if k == 0 else ("ending" if k == num_clips - 1 else "showcase")),
                    scene_classification=sc_class,
                    generation_method="ai_video",
                    speaking_category=sp_cat,
                    has_human_character=bool(is_influencer_ad and not use_img_ref),
                    should_speak=bool(is_influencer_ad and not use_img_ref and voiceover_enabled),
                    lipsync_required=bool(is_influencer_ad and not use_img_ref and voiceover_enabled),
                    use_product_reference_for_video=use_img_ref,
                    visual=(
                        f"AI cinematic showcase bringing {prod_name} brand image to life"
                        if use_img_ref else f"{char_lock or 'Dynamic presenter'} presenting {subject}"
                    ),
                    camera_movement=["push_in", "lateral_dolly_right", "orbit_arc", "pull_out"][k % 4],
                    on_screen_text=prod_name[:24],
                    voiceover=vo_line,
                    tts_text=tts_line,
                    speaker_id=sp_id,
                    speaker_name=sp_name,
                    speaker_role=sp_role,
                    speaker_gender=sp_gen,
                    voice_style=("excited_creator" if sp_role == "character" else "warm_storyteller"),
                    transition="crossfade" if k == 0 else "flash",
                    ai_video_prompt=(
                        f"Cinematic {ar} commercial AI video motion around {subject} ({prod_name}), smooth camera glide, studio rim lighting, no text"
                        if use_img_ref else f"{char_lock + '. ' if char_lock else ''}Cinematic {ar} commercial clip of {subject} ({prod_name}), natural motion, studio lighting, no text"
                    ),
                )
            )

        return VideoProductionPlan(
            brief=VideoIntentBrief(
                intent_type="product_ad" if has_uploaded_images else "brand_storytelling",
                industry=prod_cat,
                user_provided_facts={"product_or_topic": prod_name},
                character_consistency_lock=char_lock,
                requires_voiceover=voiceover_enabled,
                requires_music=music_enabled,
                requires_ai_video=requires_ai_video,
                is_influencer_ad=is_influencer_ad,
                target_ai_seconds=sum(s.duration_seconds for s in scenes if s.scene_classification in ("AI_VIDEO", "AI_IMAGE_TO_VIDEO")),
                target_ffmpeg_seconds=sum(s.duration_seconds for s in scenes if s.scene_classification == "FFMPEG_ANIMATION"),
            ),
            cost_mode=cost_mode,
            total_duration=sum(s.duration_seconds for s in scenes),
            aspect_ratio=ar,
            title=prod_name,
            hook=f"Discover {prod_name}",
            hook_headline="Discover",
            hook_highlight=prod_name[:24],
            cta=f"Explore {prod_name}",
            caption=f"{subject}\n\nExplore {prod_name} today.",
            hashtags=["#reels", "#trending", "#brand"],
            scenes=scenes,
            master_ai_video_prompt=f"{char_lock + '. ' if char_lock else ''}Cinematic {ar} commercial showcase of {subject}, smooth camera movement, no text",
        )
