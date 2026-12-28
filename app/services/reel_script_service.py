import json
import logging
import re
from typing import Optional, Dict, Any, List

from app.ai.factory import AIProviderFactory
from app.ai.prompts.reel import get_reel_script_prompt, detect_product_domain
from app.schemas.reel import ReelScript, ReelScene

logger = logging.getLogger(__name__)

FORBIDDEN_KEYWORDS_MAP = {
    "laptop_computer": ["saree", "sari", "lehenga", "choli", "dupatta", "zari", "lipstick", "mascara", "skincare", "serum", "necklace", "biryani"],
    "electronics_tech": ["saree", "sari", "lehenga", "choli", "dupatta", "zari", "lipstick", "mascara", "skincare", "serum", "necklace", "biryani"],
    "saree_ethnic": ["laptop", "macbook", "computer", "notebook", "desktop", "motherboard", "processor", "smartwatch", "lipstick", "serum", "biryani"],
    "lehenga_ethnic": ["laptop", "macbook", "computer", "notebook", "desktop", "motherboard", "processor", "smartwatch", "lipstick", "serum", "biryani"],
    "skincare_beauty": ["laptop", "macbook", "computer", "saree", "lehenga", "biryani", "burger", "pizza", "shoes", "sneakers"],
    "cosmetics_fragrance": ["laptop", "macbook", "computer", "saree", "lehenga", "biryani", "burger", "pizza"],
    "food_dining": ["laptop", "macbook", "computer", "saree", "lehenga", "lipstick", "serum", "diamond ring", "necklace"],
    "jewellery_luxury": ["laptop", "macbook", "computer", "saree", "lehenga", "food", "burger", "biryani"]
}

FESTIVAL_KEYWORDS = ["diwali", "diya", "diyas", "rangoli", "firecrackers", "patakhe", "holi", "eid", "christmas", "santa"]


def _normalize_scene_durations(script: ReelScript, target_duration: int) -> ReelScript:
    """
    Guarantees that sum(sc.duration_seconds) equals the user's exact selected target_duration
    (e.g., 15s, 30s, 45s) regardless of how many scenes the LLM emitted.
    """
    target = max(5, int(target_duration or 15))
    scenes = list(script.scenes or [])
    if not scenes:
        return script

    raw_durs = [max(1, int(getattr(sc, "duration_seconds", 4) or 4)) for sc in scenes]
    total_raw = sum(raw_durs)

    if total_raw <= 0:
        base = target // len(scenes)
        scaled = [max(2, base) for _ in scenes]
    else:
        scaled = [max(2, int(round((d / total_raw) * target))) for d in raw_durs]

    diff = target - sum(scaled)
    idx = 0
    while diff != 0 and scenes:
        pos = idx % len(scaled)
        if diff > 0:
            scaled[pos] += 1
            diff -= 1
        elif scaled[pos] > 2:
            scaled[pos] -= 1
            diff += 1
        else:
            # Safety guard if min-2 floor prevents shrinking all scenes
            break
        idx += 1

    # If target < 2 * len(scenes), allow 1s scenes cleanly
    if sum(scaled) != target:
        diff = target - sum(scaled)
        pos = 0
        while diff != 0 and pos < len(scaled) * 4:
            p = pos % len(scaled)
            if diff > 0:
                scaled[p] += 1
                diff -= 1
            elif scaled[p] > 1:
                scaled[p] -= 1
                diff += 1
            pos += 1

    for sc, dur in zip(scenes, scaled):
        sc.duration_seconds = dur

    script.duration_seconds = sum(scaled)
    script.scenes = scenes
    return script


def validate_and_sanitize_storyboard(
    script: ReelScript,
    product: dict,
    festival_theme: str = "none",
    generation_mode: str = "product",
    aspect_ratio: str = "9:16"
) -> ReelScript:
    """
    Validates every scene against the locked product/prompt context and requested festival theme.
    """
    prod_name = product.get("name", "Product")
    prod_cat = product.get("category", "")
    prod_desc = product.get("description", "")
    domain = detect_product_domain(prod_name, prod_cat, prod_desc)
    forbidden_words = FORBIDDEN_KEYWORDS_MAP.get(domain, [])
    ar_label = {"1:1": "1:1 square", "16:9": "16:9 widescreen", "4:5": "4:5 portrait", "9:16": "9:16 vertical"}.get(
        (aspect_ratio or "9:16").strip(), "9:16 vertical"
    )

    is_festival_allowed = bool(festival_theme and festival_theme.lower() not in ["none", "null", "false", ""])
    is_custom_prompt = (generation_mode or "product").lower() in ("prompt", "veo")

    script.primary_product = prod_name
    script.product_category = prod_cat

    sanitized_scenes = []
    for sc in script.scenes:
        visual_text = (sc.visual or "").lower()
        voice_text = (sc.voiceover or "").lower()
        veo_text = (sc.veo_prompt or "").lower()

        has_forbidden_category = False if is_custom_prompt else any(
            fw in visual_text or fw in voice_text or fw in veo_text for fw in forbidden_words
        )

        has_unrequested_festival = False
        if not is_festival_allowed and not is_custom_prompt:
            has_unrequested_festival = any(
                fk in visual_text or fk in voice_text or fk in veo_text for fk in FESTIVAL_KEYWORDS
            )

        if has_forbidden_category or has_unrequested_festival:
            logger.warning(
                f"Scene {sc.scene_number} violated product context rules (forbidden_cat={has_forbidden_category}, "
                f"unrequested_fest={has_unrequested_festival}). Sanitizing scene to lock on '{prod_name}'."
            )
            sc.visual = f"Cinematic detailed showcase of {prod_name}, highlighting authentic features and premium design in a professional studio setting."
            sc.veo_prompt = (
                f"Photorealistic {ar_label} commercial advertisement of {prod_name}, "
                f"cinematic studio lighting, smooth camera movement, highly detailed surface texture."
            )
            sc.negative_prompt = (
                f"unrelated products, {', '.join(forbidden_words[:4])}, blurry, distorted, low quality, morphing objects"
            )

        sc.main_subject = prod_name
        sc.product_identity = prod_name
        sanitized_scenes.append(sc)

    script.scenes = sanitized_scenes
    return script


class ReelScriptService:
    def __init__(self):
        self.provider = AIProviderFactory.get_provider()

    @staticmethod
    def _unwrap_parsed(parsed: Any) -> Optional[Dict[str, Any]]:
        if not parsed:
            return None
        if isinstance(parsed, list) and len(parsed) > 0 and isinstance(parsed[0], dict):
            parsed = parsed[0]
        if isinstance(parsed, dict):
            if "scenes" in parsed or "title" in parsed:
                return parsed
            # Check if wrapped in a single key like {"product_name": {...}} or {"data": {...}}
            for val in parsed.values():
                if isinstance(val, dict) and ("scenes" in val or "title" in val or "primary_product" in val):
                    return val
            return parsed
        return None

    @classmethod
    def _extract_and_parse_json(cls, content: str) -> Optional[Dict[str, Any]]:
        if not content:
            return None
        content = content.strip()

        # 1. Try json_repair directly
        try:
            import json_repair
            parsed = json_repair.loads(content)
            unwrapped = cls._unwrap_parsed(parsed)
            if unwrapped:
                return unwrapped
        except Exception:
            pass

        # 2. Standard json.loads
        try:
            parsed = json.loads(content)
            unwrapped = cls._unwrap_parsed(parsed)
            if unwrapped:
                return unwrapped
        except Exception:
            pass

        # 3. Extract markdown code fences ```json ... ```
        match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', content)
        candidate = match.group(1).strip() if match else content

        try:
            import json_repair
            parsed = json_repair.loads(candidate)
            unwrapped = cls._unwrap_parsed(parsed)
            if unwrapped:
                return unwrapped
        except Exception:
            pass

        try:
            parsed = json.loads(candidate)
            unwrapped = cls._unwrap_parsed(parsed)
            if unwrapped:
                return unwrapped
        except Exception:
            pass

        # 4. Extract from first '{' to last '}'
        start_idx = candidate.find('{')
        end_idx = candidate.rfind('}')
        if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
            slice_text = candidate[start_idx:end_idx+1]
            try:
                import json_repair
                parsed = json_repair.loads(slice_text)
                unwrapped = cls._unwrap_parsed(parsed)
                if unwrapped:
                    return unwrapped
            except Exception:
                pass
            try:
                parsed = json.loads(slice_text)
                unwrapped = cls._unwrap_parsed(parsed)
                if unwrapped:
                    return unwrapped
            except Exception:
                pass

        # 5. If truncated, repair from first '{' to end
        if start_idx != -1:
            tail_text = candidate[start_idx:]
            try:
                import json_repair
                parsed = json_repair.loads(tail_text)
                unwrapped = cls._unwrap_parsed(parsed)
                if unwrapped:
                    return unwrapped
            except Exception:
                pass

        return None

    async def generate_script(
        self,
        product: dict,
        brand: dict,
        objective: str,
        platform: str,
        duration: int,
        language: str,
        tone: str,
        offer: str = None,
        additional_instruction: str = None,
        generation_mode: str = "product",
        festival_theme: str = "none",
        use_brand_kit: bool = False,
        aspect_ratio: str = "9:16",
        cost_mode: str = "balanced",
        has_uploaded_images: bool = False,
        uploaded_image_count: int = 0,
        voiceover_enabled: bool = True,
        music_enabled: bool = True,
    ) -> ReelScript:
        # Use modular VideoDirector for universal multi-industry & hybrid scene planning
        try:
            from app.ai.video_engine import VideoDirector

            director = VideoDirector()
            plan = await director.create_production_plan(
                product=product,
                brand=brand,
                objective=objective,
                platform=platform,
                duration=int(duration or 15),
                language=language,
                tone=tone,
                offer=offer,
                additional_instruction=additional_instruction,
                generation_mode=generation_mode,
                festival_theme=festival_theme,
                use_brand_kit=use_brand_kit,
                aspect_ratio=aspect_ratio,
                cost_mode=cost_mode if cost_mode in ("economy", "balanced", "premium") else "balanced",
                has_uploaded_images=has_uploaded_images,
                uploaded_image_count=uploaded_image_count,
                voiceover_enabled=voiceover_enabled,
                music_enabled=music_enabled,
            )

            mapped_scenes = [
                ReelScene(
                    scene_number=sc.scene_number,
                    duration_seconds=sc.duration_seconds,
                    narrative_role=sc.narrative_role,
                    scene_classification=sc.scene_classification,
                    generation_method=sc.generation_method,
                    speaking_category=sc.speaking_category,
                    has_human_character=sc.has_human_character,
                    should_speak=sc.should_speak,
                    lipsync_required=sc.lipsync_required,
                    use_product_reference_for_video=sc.use_product_reference_for_video,
                    visual=sc.visual,
                    voiceover=sc.voiceover,
                    tts_text=sc.tts_text,
                    speaker_id=sc.speaker_id,
                    speaker_name=sc.speaker_name,
                    speaker_role=sc.speaker_role,
                    speaker_gender=sc.speaker_gender,
                    voice_style=sc.voice_style,
                    on_screen_text=sc.on_screen_text,
                    transition=sc.transition,
                    camera_movement=sc.camera_movement,
                    subject_movement=sc.subject_movement,
                    environment=sc.environment,
                    lighting_environment=sc.lighting,
                    composition=sc.composition,
                    product_placement=sc.product_placement,
                    audio_cue=sc.audio_cue,
                    main_subject=product.get("name") or plan.title,
                    product_identity=plan.brief.product_consistency_lock or product.get("name"),
                    veo_prompt=sc.ai_video_prompt or sc.visual,
                    image_prompt=sc.image_prompt or sc.visual,
                    negative_prompt=sc.negative_prompt or plan.negative_constraints,
                )
                for sc in plan.scenes
            ]

            script = ReelScript(
                title=plan.title,
                objective=objective,
                advertising_objective=plan.brief.intent_type,
                visual_concept=plan.brief.emotional_hook,
                style_direction=plan.brief.visual_style,
                target_audience=plan.brief.target_audience,
                primary_product=product.get("name") or plan.title,
                product_category=plan.brief.industry,
                generation_mode=generation_mode,
                festival_theme=festival_theme,
                veo_video_prompt=plan.master_ai_video_prompt,
                negative_constraints=plan.negative_constraints,
                hook=plan.hook,
                hook_headline=plan.hook_headline,
                hook_highlight=plan.hook_highlight,
                trending_audio=plan.trending_audio,
                creator_name=plan.creator_name,
                duration_seconds=plan.total_duration,
                language=language,
                tone=tone,
                scenes=mapped_scenes,
                cta=plan.cta,
                caption=plan.caption,
                hashtags=plan.hashtags,
                cost_mode=plan.cost_mode,
                creative_plan=plan.model_dump(),
            )
            script = validate_and_sanitize_storyboard(
                script, product, festival_theme, generation_mode=generation_mode, aspect_ratio=aspect_ratio
            )
            script = _normalize_scene_durations(script, int(duration or 15))
            return script
        except Exception as dir_err:
            logger.warning(f"VideoDirector fallback to legacy script prompt: {dir_err}")

        prompt = get_reel_script_prompt(
            product=product,
            brand=brand,
            objective=objective,
            platform=platform,
            duration=duration,
            language=language,
            tone=tone,
            offer=offer,
            additional_instruction=additional_instruction,
            generation_mode=generation_mode,
            festival_theme=festival_theme,
            use_brand_kit=use_brand_kit,
            aspect_ratio=aspect_ratio
        )
        
        system_prompt = (
            "You are a professional commercial film director and storyboard producer. "
            "Follow the exact requested prompt, framing aspect ratio, and scene duration sum. Output only valid JSON."
        )
        
        try:
            response = await self.provider.generate_text(
                prompt=prompt,
                system_prompt=system_prompt,
                temperature=0.65,
                response_format={"type": "json_object"},
                max_tokens=3000
            )
            
            content = response.get("text", "").strip()
            
            parsed_json = self._extract_and_parse_json(content)
            if not parsed_json:
                raise ValueError(f"Could not parse valid JSON from AI response: {content[:200]}")
            # Validate with Pydantic
            script = ReelScript(**parsed_json)

            # Enforce Product/Prompt Context Validation & exact target duration sum
            script = validate_and_sanitize_storyboard(
                script, product, festival_theme, generation_mode=generation_mode, aspect_ratio=aspect_ratio
            )
            script = _normalize_scene_durations(script, int(duration or 15))

            return script
            
        except Exception as e:
            logger.error(f"Error generating reel script/plan: {e}")
            raise e
