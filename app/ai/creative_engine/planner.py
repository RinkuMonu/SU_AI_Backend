import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from app.ai.creative_engine.schemas import (
    AiAssumptions,
    CreativeAnalysisResult,
    CreativeDirectionPlan,
    CreativeIntent,
    ExtractedFacts,
    OnImageCopy,
    SubjectIntelligence,
)
from app.ai.prompts.language_utils import detect_prompt_language

_log = logging.getLogger(__name__)


_UNIFIED_PLANNER_SYSTEM_PROMPT = """You are an elite Creative Strategist, Art Director, and Social Media Copywriter.
In ONE unified pass, understand any user prompt (product ad, service promo, festival wish, educational tip, quote, event, lifestyle), separate user facts from AI assumptions, design the visual creative direction, and write engaging social copy.

CRITICAL RULES:
1. SUPPORT EVERY POST TYPE — NEVER assume everything is a product ad:
   - product_advertisement / promotional_offer: Hero product/offer, desire-inducing setting, crisp headline + exact price/offer badge (if given) + short CTA pill.
   - festival_greeting: Warm cultural atmosphere, festive lighting, short celebratory headline, NO unrequested price/sales spam.
   - educational_infographic: Clean editorial graphic/metaphor with generous negative space and one punchy short title (keep detailed tips in `caption`, NOT crammed inside the image).
   - quote_inspiration: Atmospheric backdrop with clean high-contrast focal typography.
   - service_promotion / announcement_event / brand_storytelling / lifestyle_engagement: Authentic niche-appropriate scene & hook.
2. STRICT FACT VS. ASSUMPTION SEPARATION:
   - `user_provided` contains ONLY explicit facts from user prompt, product/business DB, Brand Kit, or attached reference images. Preserve exact prices, discounts, numbers, dates, and names verbatim.
   - `ai_assumptions` lists creative additions AI proposes where user left details open (invent a fitting `fictional_brand_name` ONLY if it is an ad/branded post with no brand name given; NEVER invent fake prices, medical/organic/FDA claims, or fake stats).
3. ON-IMAGE TEXT DISCIPLINE (SHARP & UNCLUTTERED):
   - Keep on-image text ultra-concise so it renders crisply on the first attempt:
     * `headline`: 2 to 6 punchy words max.
     * `price_or_badge`: exact price/discount ONLY if provided or implied (e.g. "$10", "20% OFF"), else null.
     * `cta_pill`: 2 to 3 words ONLY for ads/offers/events, else null.
   - Match `output_language` naturally in social `caption` and `headline` (Hindi Devanagari, crisp Hinglish, or English).
4. BRAND KIT PRIORITY:
   - When Brand Kit is active, harmonize `color_palette`, voice, and mood with Brand Kit. Otherwise pick the best cohesive palette for the topic dynamically.

Return ONLY valid JSON matching the exact schema."""


class CreativePlanner:
    """Single-call fast engine executing Stages 1-4 together (~2-3s instead of 2 sequential LLM calls)."""

    async def plan(
        self,
        provider: Any,
        *,
        user_prompt: Optional[str],
        requested_objective: Optional[str],
        requested_language: Optional[str],
        content_type: str,
        platform: str,
        aspect_ratio: str,
        business: Dict[str, Any],
        brand: Optional[Dict[str, Any]],
        product: Dict[str, Any],
        products: Optional[List[Dict[str, Any]]] = None,
        use_brand_kit: bool = False,
        manual_brand: Optional[Dict[str, Any]] = None,
        pil_refs: Optional[List[Any]] = None,
    ) -> Tuple[CreativeAnalysisResult, CreativeDirectionPlan]:
        raw_prompt = (user_prompt or "").strip()
        effective_lang = detect_prompt_language(raw_prompt, explicit_language=requested_language)

        bus_ctx = {
            k: v
            for k, v in {
                "business_name": (business or {}).get("name") or (business or {}).get("business_name"),
                "category": (business or {}).get("category") or (business or {}).get("business_category"),
                "description": (business or {}).get("description") or (business or {}).get("business_description"),
                "city": (business or {}).get("city"),
            }.items()
            if v
        }

        brand_ctx: Dict[str, Any] = {}
        if use_brand_kit and brand and any(brand.values()):
            colors = [c for c in [brand.get("primary_color"), brand.get("secondary_color"), brand.get("accent_color")] if c]
            brand_ctx = {
                "brand_name": brand.get("brand_name") or brand.get("business_name"),
                "tagline": brand.get("tagline"),
                "brand_voice": brand.get("brand_voice") or brand.get("tone"),
                "visual_style": brand.get("visual_style") or brand.get("social_style"),
                "colors": colors,
                "has_logo_overlay": bool(brand.get("logo_url")),
            }
        elif manual_brand and any(manual_brand.values()):
            brand_ctx = dict(manual_brand)
        brand_ctx = {k: v for k, v in brand_ctx.items() if v}

        prod_ctx = {}
        if product and any(product.values()):
            prod_ctx = {
                k: v
                for k, v in {
                    "name": product.get("name"),
                    "description": product.get("description"),
                    "price": product.get("price"),
                    "sale_price": product.get("sale_price"),
                    "category": product.get("category"),
                    "features": product.get("features"),
                }.items()
                if v
            }

        multi_prods = [
            {"name": p.get("name"), "price": p.get("price"), "category": p.get("category")}
            for p in (products or [])[:5]
            if isinstance(p, dict) and p.get("name")
        ]

        has_refs = bool(pil_refs)
        req_obj = (requested_objective or "").strip()
        obj_hint = "(auto-detect from prompt)" if req_obj.lower() in ("", "auto", "brand_awareness") else req_obj

        unified_prompt = f"""Plan BOTH Creative Analysis and Creative Direction in a single JSON response.

INPUT:
- User Prompt: "{raw_prompt}"
- Platform: {platform or "instagram"}
- Aspect Ratio: {aspect_ratio or "1:1"}
- Content Type: {content_type or "post"}
- Objective Hint: {obj_hint}
- Output Language: {effective_lang}
- Pinned Reference Images: {len(pil_refs or [])} (if >0, preserve the real subject shown in attached image(s))
- Business: {json.dumps(bus_ctx, ensure_ascii=False) if bus_ctx else "None"}
- Brand Context: {json.dumps(brand_ctx, ensure_ascii=False) if brand_ctx else "None"}
- Product Context: {json.dumps(prod_ctx, ensure_ascii=False) if prod_ctx else "None"}
- Extra Products: {json.dumps(multi_prods, ensure_ascii=False) if multi_prods else "None"}

RETURN EXACT JSON:
{{
  "intent": {{
    "intent_type": "product_advertisement | promotional_offer | service_promotion | festival_greeting | educational_infographic | quote_inspiration | announcement_event | brand_storytelling | lifestyle_engagement",
    "subject_kind": "physical_product | service | festival_cultural | educational_concept | quote_typography | event_announcement | lifestyle_scene",
    "primary_goal": "concise goal",
    "needs_on_image_text": true or false,
    "is_commercial_ad": true or false,
    "output_language": "{effective_lang}"
  }},
  "user_provided": {{
    "topic_or_product": "exact core topic/product/festival/quote from user, or null",
    "brand_name": "explicit brand name if given, else null",
    "price": "exact price string with currency symbol if given, else null",
    "offer_or_discount": "exact discount if given, else null",
    "key_features": ["explicit features only"],
    "explicit_visual_requests": ["explicit colors/props/settings user asked for"],
    "occasion_or_theme": "occasion if stated, else null",
    "event_date_or_location": "date/location if stated, else null",
    "target_audience": "audience if stated/obvious, else null",
    "reference_subject": "if reference image attached, exact subject shown; else null",
    "reference_traits": "colors, packaging, clothing, visible label traits; else null"
  }},
  "ai_assumptions": {{
    "fictional_brand_name": "memorable brand name ONLY if ad/branded promo with no brand provided; else null",
    "inferred_occasion_or_setting": "fitting setting inferred by AI",
    "creative_additions": ["3-5 props/atmosphere/story additions"],
    "assumptions_note": "1-sentence note clarifying what AI added creatively vs user facts"
  }},
  "intelligence": {{
    "category": "specific niche/category",
    "emotional_hook": "why a viewer stops scrolling",
    "selling_or_value_points": ["2-4 truthful, claim-safe value points"],
    "claim_safety_notes": ["claims avoided"]
  }},
  "direction": {{
    "visual_medium": "specific style (commercial studio photography, warm festive editorial illustration, minimalist typography poster, etc.)",
    "color_palette": ["2-4 cohesive hex codes or color names"],
    "background_and_setting": "specific background & negative space zones",
    "composition_layout": "spatial framing tailored to {aspect_ratio or '1:1'}",
    "lighting_and_mood": "lighting & mood",
    "typography_style": "font personality & contrast",
    "visual_elements": ["3-5 supporting visual props or accents"],
    "on_image_copy": {{
      "include_text": true or false,
      "headline": "2-6 punchy words (or null if include_text=false)",
      "price_or_badge": "exact price/offer badge ONLY if given/implied, else null",
      "cta_pill": "2-3 word action pill ONLY for ads/offers/events, else null"
    }},
    "headline": "social post headline in {effective_lang}",
    "caption": "engaging 2-3 paragraph caption in {effective_lang} (claim-safe)",
    "call_to_action": "closing CTA in {effective_lang}",
    "hashtags": ["#tag1", "#tag2", "#tag3", "#tag4", "#tag5"],
    "primary_text": "ad primary text if commercial ad, else null",
    "description": "short ad description if commercial ad, else null",
    "creative_direction_summary": "2 concise sentences explaining creative strategy"
  }}
}}"""

        try:
            res = await provider.generate_json(
                prompt=unified_prompt,
                system_prompt=_UNIFIED_PLANNER_SYSTEM_PROMPT,
                images=pil_refs if has_refs else None,
                temperature=0.45,
                max_tokens=1900,
            )
            if isinstance(res, dict) and not res.get("error"):
                intent_raw = res.get("intent") if isinstance(res.get("intent"), dict) else {}
                if (requested_language or "").lower() in ("", "auto"):
                    intent_raw["output_language"] = effective_lang
                else:
                    intent_raw.setdefault("output_language", effective_lang)

                analysis = CreativeAnalysisResult.model_validate(
                    {
                        "intent": intent_raw,
                        "user_provided": res.get("user_provided") or {},
                        "ai_assumptions": res.get("ai_assumptions") or {},
                        "intelligence": res.get("intelligence") or {},
                    }
                )
                dir_raw = res.get("direction") if isinstance(res.get("direction"), dict) else {}
                if not isinstance(dir_raw.get("hashtags"), list):
                    dir_raw["hashtags"] = ["#trending", "#creative", "#brand"]
                direction = CreativeDirectionPlan.model_validate(dir_raw)

                if (
                    analysis.user_provided.price
                    and analysis.intent.is_commercial_ad
                    and direction.on_image_copy.include_text
                    and not direction.on_image_copy.price_or_badge
                ):
                    direction.on_image_copy.price_or_badge = analysis.user_provided.price

                return analysis, direction
        except Exception as exc:
            _log.warning(f"CreativePlanner fast fallback triggered: {exc}")

        # Graceful deterministic fallback
        topic = raw_prompt or (product or {}).get("name") or (business or {}).get("name") or "Featured Post"
        price = str(product.get("price")) if (product or {}).get("price") is not None else None
        is_ad = bool(content_type in ("ad", "advertisement") or price)
        analysis = CreativeAnalysisResult(
            intent=CreativeIntent(
                intent_type="product_advertisement" if is_ad else "lifestyle_engagement",
                subject_kind="physical_product" if (product or {}).get("name") else "lifestyle_scene",
                primary_goal="drive_sales" if is_ad else "engage_audience",
                needs_on_image_text=is_ad,
                is_commercial_ad=is_ad,
                output_language=effective_lang,
            ),
            user_provided=ExtractedFacts(
                topic_or_product=topic,
                brand_name=(brand or {}).get("brand_name") or (business or {}).get("name"),
                price=price,
            ),
            ai_assumptions=AiAssumptions(
                creative_additions=["Balanced studio lighting", "Clean negative space"],
                assumptions_note="Fallback creative defaults used while keeping user prompt intact.",
            ),
            intelligence=SubjectIntelligence(
                category=(product or {}).get("category") or (business or {}).get("category") or "Social Media Post",
                emotional_hook="Clean visual clarity aligned to user prompt",
            ),
        )
        direction = CreativeDirectionPlan(
            visual_medium="clean commercial studio photography",
            color_palette=["#1E293B", "#F59E0B", "#FFFFFF"],
            background_and_setting="clean studio backdrop with soft atmospheric depth",
            composition_layout=f"balanced framing for {aspect_ratio or '1:1'} with clean negative space",
            lighting_and_mood="crisp natural studio lighting with subtle highlights",
            on_image_copy=OnImageCopy(
                include_text=is_ad,
                headline=topic[:36] if is_ad else None,
                price_or_badge=price,
                cta_pill="Explore Now" if is_ad else None,
            ),
            headline=topic[:80],
            caption=f"{topic}\n\n" + (f"Available now at {price}. " if price else "") + "Crafted to stand out.",
            call_to_action="Explore more today." if is_ad else "Save and share!",
            hashtags=["#trending", "#creative", "#quality"],
            creative_direction_summary="Clean, balanced framing tailored to the user's request.",
        )
        return analysis, direction
