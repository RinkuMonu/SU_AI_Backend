import json
import logging
from typing import Any, Dict, List, Optional

from app.ai.creative_engine.schemas import (
    CreativeAnalysisResult,
    CreativeDirectionPlan,
    OnImageCopy,
)

_log = logging.getLogger(__name__)


_DIRECTOR_SYSTEM_PROMPT = """You are an Award-Winning Creative Director & Social Media Copywriter.
Given the structured Creative Analysis (Intent, User Facts, AI Assumptions, Subject Intelligence) and optional Brand Kit, design a scroll-stopping, first-shot-ready visual and copy plan.

DESIGN PRINCIPLES FOR FIRST-SHOT WOW QUALITY:
1. ADAPT TO ANY POST TYPE (never force product-ad layouts onto non-product posts):
   - product_advertisement / promotional_offer: Hero product lighting, appetite/desire-inducing textures/props, clear negative space for headline + optional price/offer badge + short CTA pill.
   - festival_greeting: Rich authentic cultural warmth, festive glow, tasteful celebration elements, short warm greeting headline, NO aggressive sales clutter unless user asked for an offer.
   - educational_infographic: Crisp editorial graphic design or clean metaphorical visual with generous negative space and one ultra-clear short title/hook (never cram paragraphs of tiny unreadable text into the generated image — put detailed points in the caption!).
   - quote_inspiration: Atmospheric, minimalist editorial backdrop with strong contrast and clean focal typography for the short quote.
   - service_promotion / announcement_event / brand_storytelling / lifestyle_engagement: Authentic real-world scene or elevated brand editorial visual tailored to the niche and emotional hook.
2. ON-IMAGE TEXT DISCIPLINE (CRITICAL FOR ZERO GARBLED TEXT):
   - AI image generators produce the sharpest, most professional posts when on-image text is concise and uncluttered.
   - If `on_image_copy.include_text` is true:
     * `headline`: MAX 2 to 6 punchy words.
     * `price_or_badge`: exact price/discount if user provided one (e.g., "$10", "30% OFF"), else null.
     * `cta_pill`: MAX 2 to 3 words (e.g., "Order Fresh", "Book Now", "Explore More") — ONLY if commercial/actionable, else null.
   - For Hindi/Hinglish prompts: write the social `caption` and `headline` naturally in the requested language (`Hindi` Devanagari or crisp `Hinglish`), while keeping `on_image_copy` text ultra-short and crystal-clear (use short crisp English/Hinglish words on the graphic itself when Devanagari could risk rendering artifacts, unless it is a 1–2 word festive greeting).
3. RESPECT BRAND KIT WHEN ACTIVE:
   - If Brand Kit is enabled and provides colors/tone/style, harmonize `color_palette` and mood with the Brand Kit.
   - Otherwise, craft a fresh, category-appropriate color palette and visual direction dynamically (no generic defaults).
4. NEVER INVENT UNVERIFIED CLAIMS:
   - Keep `caption`, `on_image_copy`, and `headline` strictly compliant with `claim_safety_notes` and `user_provided` facts.

Return ONLY valid JSON matching the exact schema."""


class CreativeDirector:
    """Stage 4: Translates creative analysis into concrete art direction, typography/copy plan, and social caption."""

    async def direct(
        self,
        provider: Any,
        *,
        analysis: CreativeAnalysisResult,
        raw_user_prompt: Optional[str],
        platform: str,
        aspect_ratio: str,
        content_type: str,
        use_brand_kit: bool = False,
        brand: Optional[Dict[str, Any]] = None,
        manual_brand: Optional[Dict[str, Any]] = None,
        pil_refs: Optional[List[Any]] = None,
    ) -> CreativeDirectionPlan:
        brand_directives: Dict[str, Any] = {}
        if use_brand_kit and brand and any(brand.values()):
            colors = [c for c in [brand.get("primary_color"), brand.get("secondary_color"), brand.get("accent_color")] if c]
            brand_directives = {
                "brand_name": brand.get("brand_name") or brand.get("business_name"),
                "colors": colors,
                "font": brand.get("font") or brand.get("heading_font"),
                "brand_voice": brand.get("brand_voice") or brand.get("tone"),
                "visual_style": brand.get("visual_style") or brand.get("social_style"),
                "tagline": brand.get("tagline"),
                "has_logo_overlay": bool(brand.get("logo_url")),
            }
        elif manual_brand and any(manual_brand.values()):
            brand_directives = {k: v for k, v in manual_brand.items() if v}
        brand_directives = {k: v for k, v in brand_directives.items() if v}

        # Effective brand name for copy/visuals (never override user's explicit brand)
        effective_brand = (
            analysis.user_provided.brand_name
            or brand_directives.get("brand_name")
            or analysis.ai_assumptions.fictional_brand_name
        )

        dir_prompt = f"""Design the complete Creative Direction & Copy Plan for this {platform or "instagram"} post.

ANALYSIS INPUT:
{analysis.model_dump_json(indent=2)}

ADDITIONAL PARAMETERS:
- Raw User Prompt: "{(raw_user_prompt or '').strip()}"
- Aspect Ratio: {aspect_ratio or "1:1"}
- Content Type: {content_type or "post"}
- Effective Brand Name (if applicable): {effective_brand or "None (generic/unbranded post)"}
- Brand Kit Directives: {json.dumps(brand_directives, ensure_ascii=False) if brand_directives else "None (choose best palette & style for this niche)"}
- Pinned Reference Images Attached: {len(pil_refs or [])} (if > 0, composition MUST preserve and hero the attached real photo(s) without replacing the subject)

REQUIRED JSON SCHEMA:
{{
  "visual_medium": "specific visual style (e.g. high-end commercial studio photography, warm festive editorial illustration, minimalist typography poster, clean architectural showcase)",
  "color_palette": ["2-4 cohesive hex codes or rich color names tailored to this exact topic/brand"],
  "background_and_setting": "rich, specific background & surface description with clean negative space zones",
  "composition_layout": "explicit spatial arrangement suited for {aspect_ratio or '1:1'} (where hero sits, where breathing room sits, camera angle/focal length)",
  "lighting_and_mood": "specific lighting setup and emotional atmosphere",
  "typography_style": "font personality & contrast treatment if text appears on image",
  "visual_elements": ["3-6 specific supporting props, textures, atmospheric details, or graphic accents that elevate visual polish"],
  "on_image_copy": {{
    "include_text": true or false,
    "headline": "2-6 crisp punchy words for inside the image (or null if include_text is false)",
    "price_or_badge": "exact price/offer badge like '$10' or '25% OFF' ONLY if user provided or strongly implied an offer; else null",
    "cta_pill": "2-3 word action pill (e.g. 'Order Fresh', 'Book Today') ONLY for commercial ads/offers/events; else null"
  }},
  "headline": "engaging social post headline in {analysis.intent.output_language}",
  "caption": "2-4 well-paced, authentic paragraphs with strong hook, value/story, and natural formatting in {analysis.intent.output_language} (NO unverified claims)",
  "call_to_action": "natural action-driving closing line in {analysis.intent.output_language}",
  "hashtags": ["#relevant1", "#relevant2", "#relevant3", "#relevant4", "#relevant5"],
  "primary_text": "ad primary text if commercial ad, else null",
  "description": "short ad description if commercial ad, else null",
  "creative_direction_summary": "2 concise sentences explaining why these colors, scene, and composition work for this post"
}}"""

        try:
            res = await provider.generate_json(
                prompt=dir_prompt,
                system_prompt=_DIRECTOR_SYSTEM_PROMPT,
                images=pil_refs if pil_refs else None,
                temperature=0.65,
                max_tokens=1600,
            )
            if isinstance(res, dict) and not res.get("error"):
                # Ensure lists/strings don't break validation
                if not isinstance(res.get("hashtags"), list):
                    res["hashtags"] = ["#trending", "#design", "#brand"]
                plan = CreativeDirectionPlan.model_validate(res)
                # Enforce exact user price if user gave one and director omitted it in an ad
                if (
                    analysis.user_provided.price
                    and analysis.intent.is_commercial_ad
                    and plan.on_image_copy.include_text
                    and not plan.on_image_copy.price_or_badge
                ):
                    plan.on_image_copy.price_or_badge = analysis.user_provided.price
                return plan
        except Exception as exc:
            _log.warning(f"CreativeDirector fallback triggered: {exc}")

        # Clean fallback
        topic = analysis.user_provided.topic_or_product or (raw_user_prompt or "Featured Post").strip()
        price = analysis.user_provided.price
        return CreativeDirectionPlan(
            visual_medium="clean commercial studio photography",
            color_palette=["#1E293B", "#F59E0B", "#FFFFFF"],
            background_and_setting="clean studio backdrop with balanced atmospheric depth and soft natural gradient",
            composition_layout=f"centered hero subject framed cleanly for {aspect_ratio or '1:1'} with uncluttered negative space",
            lighting_and_mood="crisp studio key lighting with soft shadows and warm rim highlights",
            visual_elements=analysis.ai_assumptions.creative_additions[:4] or ["clean modern styling", "subtle depth of field"],
            on_image_copy=OnImageCopy(
                include_text=bool(analysis.intent.needs_on_image_text),
                headline=topic[:40] if analysis.intent.needs_on_image_text else None,
                price_or_badge=price,
                cta_pill="Explore Now" if analysis.intent.is_commercial_ad else None,
            ),
            headline=topic[:80],
            caption=(
                f"{topic}\n\n"
                + (f"Available now at {price}. " if price else "")
                + "Crafted for quality and lasting impression."
            ).strip(),
            call_to_action="Explore more today." if analysis.intent.is_commercial_ad else "Save and share with someone who needs this.",
            hashtags=["#creative", "#quality", "#featured"],
            creative_direction_summary="Clean studio framing tailored to the user's prompt with balanced contrast and visual clarity.",
        )
