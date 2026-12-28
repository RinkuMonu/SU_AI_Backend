import json
import logging
from typing import Any, Dict, List, Optional

from app.ai.creative_engine.schemas import (
    AiAssumptions,
    CreativeAnalysisResult,
    CreativeIntent,
    ExtractedFacts,
    SubjectIntelligence,
)
from app.ai.prompts.language_utils import detect_prompt_language

_log = logging.getLogger(__name__)


_ANALYZER_SYSTEM_PROMPT = """You are a senior Creative Strategist & Visual Intelligence Analyst for social media and advertising.
Your job is to understand ANY user creative request accurately — whether it is:
- a product advertisement (e.g. beverage, fashion, tech, food, price/offer ad),
- a service promotion (salon, clinic, gym, coaching, agency, restaurant, real estate),
- a festival or cultural greeting (Diwali, Holi, Eid, New Year, Independence Day, etc.),
- an educational tip / infographic / how-to / awareness post,
- a motivational quote / founder thought / lifestyle storytelling post,
- an event / grand opening / hiring / webinar announcement.

CRITICAL RULES:
1. Do NOT assume every prompt is a physical product ad. Respect the user's actual request!
   - If the user asks for a Diwali greeting, motivational quote, fitness tip, or cafe ambiance post, classify it accurately and DO NOT invent fake prices or pushy sales badges.
   - If the user asks for a product ad or offer (e.g., "orange juice advertisement for $10"), capture every explicit fact accurately.
2. STRICT FACT VS. ASSUMPTION SEPARATION:
   - `user_provided` must contain ONLY details explicitly given by the user prompt, database product/business context, Brand Kit, or visible in attached reference images. Preserve exact prices, numbers, currencies, discounts, dates, and names verbatim.
   - `ai_assumptions` should list ONLY thoughtful, optional creative additions where the user left details open (e.g., proposing a fictional brand name ONLY if it is a branded ad/promotion with no brand given; never fabricate fake prices, statistics, or medical/legal/organic certifications).
3. CLAIM SAFETY:
   - Suggest attractive, believable value points without inventing unverified factual claims (no fake "100% cure", "clinically proven", "FDA approved", "organic certified", or "#1 award" unless explicitly provided).
4. REFERENCE IMAGES:
   - If reference images are attached, identify what is actually in them (`reference_subject` and `reference_traits` — whether product, founder portrait, storefront, food dish, etc.).

Return ONLY valid JSON matching the exact schema requested."""


class CreativeAnalyzer:
    """Runs Stages 1-3 (Intent Understanding, Fact/Assumption Extraction, Subject Intelligence) in one structured call."""

    async def analyze(
        self,
        provider: Any,
        *,
        user_prompt: Optional[str],
        requested_objective: Optional[str],
        requested_language: Optional[str],
        content_type: str,
        platform: str,
        business: Dict[str, Any],
        brand: Optional[Dict[str, Any]],
        product: Dict[str, Any],
        products: Optional[List[Dict[str, Any]]] = None,
        use_brand_kit: bool = False,
        manual_brand: Optional[Dict[str, Any]] = None,
        pil_refs: Optional[List[Any]] = None,
    ) -> CreativeAnalysisResult:
        raw_prompt = (user_prompt or "").strip()
        effective_lang = detect_prompt_language(raw_prompt, explicit_language=requested_language)

        # Build concise context snapshot for the analyzer
        bus_ctx = {
            "business_name": (business or {}).get("name") or (business or {}).get("business_name"),
            "category": (business or {}).get("category") or (business or {}).get("business_category"),
            "description": (business or {}).get("description") or (business or {}).get("business_description"),
            "city": (business or {}).get("city"),
        }
        bus_ctx = {k: v for k, v in bus_ctx.items() if v}

        brand_ctx: Dict[str, Any] = {}
        if use_brand_kit and brand and any(brand.values()):
            brand_ctx = {
                "brand_name": brand.get("brand_name") or brand.get("business_name"),
                "tagline": brand.get("tagline"),
                "brand_voice": brand.get("brand_voice") or brand.get("tone"),
                "visual_style": brand.get("visual_style") or brand.get("social_style"),
                "primary_color": brand.get("primary_color"),
                "secondary_color": brand.get("secondary_color"),
                "accent_color": brand.get("accent_color"),
            }
        elif manual_brand and any(manual_brand.values()):
            brand_ctx = {k: v for k, v in manual_brand.items() if v}
        brand_ctx = {k: v for k, v in brand_ctx.items() if v}

        prod_ctx = {}
        if product and any(product.values()):
            prod_ctx = {
                "name": product.get("name"),
                "description": product.get("description"),
                "price": product.get("price"),
                "sale_price": product.get("sale_price"),
                "category": product.get("category"),
                "features": product.get("features"),
            }
            prod_ctx = {k: v for k, v in prod_ctx.items() if v}

        multi_prods = []
        if products:
            for p in products[:5]:
                if isinstance(p, dict) and p.get("name"):
                    multi_prods.append({"name": p.get("name"), "price": p.get("price"), "category": p.get("category")})

        has_refs = bool(pil_refs)
        req_obj = (requested_objective or "").strip()
        obj_hint = "(auto-detect from prompt)" if req_obj.lower() in ("", "auto", "brand_awareness") else req_obj

        analysis_prompt = f"""Analyze this social media / creative request and return ONLY valid JSON.

INPUT CONTEXT:
- User Prompt: "{raw_prompt}"
- Platform: {platform or "instagram"}
- Requested Content Type: {content_type or "post"}
- Objective Hint: {obj_hint}
- Detected Language: {effective_lang}
- Attached Reference Images Count: {len(pil_refs or [])}
- Business Profile: {json.dumps(bus_ctx, ensure_ascii=False) if bus_ctx else "None"}
- Brand Context: {json.dumps(brand_ctx, ensure_ascii=False) if brand_ctx else "None"}
- Selected Product Context: {json.dumps(prod_ctx, ensure_ascii=False) if prod_ctx else "None"}
- Additional Products: {json.dumps(multi_prods, ensure_ascii=False) if multi_prods else "None"}

REQUIRED JSON SCHEMA:
{{
  "intent": {{
    "intent_type": "one of: product_advertisement, promotional_offer, service_promotion, festival_greeting, educational_infographic, quote_inspiration, announcement_event, brand_storytelling, lifestyle_engagement",
    "subject_kind": "one of: physical_product, service, festival_cultural, educational_concept, quote_typography, event_announcement, lifestyle_scene",
    "primary_goal": "concise goal string (e.g. drive_sales, celebrate_festival, educate_audience, build_trust, inspire_followers, announce_event)",
    "needs_on_image_text": true or false (true when visual headline/price/quote/banner text makes the post stronger; false for pure clean photography/lifestyle posts where text would clutter),
    "is_commercial_ad": true or false,
    "output_language": "{effective_lang}"
  }},
  "user_provided": {{
    "topic_or_product": "exact core topic/product/service/festival requested by user, or null",
    "brand_name": "exact brand name from prompt/brand_ctx/business_ctx ONLY if explicitly meaningful here, else null",
    "price": "exact price string with currency symbol if user or product gave one (e.g. '$10', '₹499'), else null",
    "offer_or_discount": "exact discount/promo if user gave one (e.g. '20% OFF', 'Buy 1 Get 1'), else null",
    "key_features": ["explicitly stated features/details only"],
    "explicit_visual_requests": ["exact visual elements/colors/mood/settings user asked for"],
    "occasion_or_theme": "festival, season, or campaign occasion if stated, else null",
    "event_date_or_location": "date/time/city if stated, else null",
    "target_audience": "target audience if stated or obvious from business, else null",
    "reference_subject": "if reference image(s) attached, concrete description of the main subject shown; else null",
    "reference_traits": "visible colors, packaging, clothing, style, text on label from reference image(s); else null"
  }},
  "ai_assumptions": {{
    "fictional_brand_name": "if this is an ad/branded post and NO brand name exists in prompt/brand_ctx/business_ctx (or business_ctx is generic 'My Business'), invent a memorable fitting brand name; otherwise null",
    "inferred_occasion_or_setting": "fitting setting/vibe inferred by AI if user didn't specify one",
    "creative_additions": ["list of visual props, atmosphere, or storytelling angles AI proposes adding"],
    "assumptions_note": "1-sentence note clarifying what AI added creatively vs what the user specified"
  }},
  "intelligence": {{
    "category": "specific niche/category (e.g. Fresh Beverage, Real Estate, Salon & Beauty, Tech Tips, Diwali Culture, Fitness Coaching)",
    "emotional_hook": "why a viewer stops scrolling for this specific post",
    "selling_or_value_points": ["2-4 compelling, truthful value/benefit points or key takeaways — NO unverified health/scientific/legal claims"],
    "claim_safety_notes": ["1-2 reminders on claims avoided (e.g. avoided unverified organic/medical claims)"]
  }}
}}"""

        try:
            res = await provider.generate_json(
                prompt=analysis_prompt,
                system_prompt=_ANALYZER_SYSTEM_PROMPT,
                images=pil_refs if has_refs else None,
                temperature=0.35,
                max_tokens=1200,
            )
            if isinstance(res, dict) and not res.get("error"):
                # Guarantee output_language matches prompt detection when requested was auto
                if isinstance(res.get("intent"), dict):
                    res["intent"].setdefault("output_language", effective_lang)
                    if (requested_language or "").lower() in ("", "auto"):
                        res["intent"]["output_language"] = effective_lang
                return CreativeAnalysisResult.model_validate(res)
        except Exception as exc:
            _log.warning(f"CreativeAnalyzer fallback triggered: {exc}")

        # Safe fallback preserving user prompt and product/brand context
        fallback_topic = raw_prompt or (product or {}).get("name") or (business or {}).get("name") or "Featured Post"
        fallback_price = None
        if (product or {}).get("price") is not None:
            fallback_price = str(product.get("price"))
        fallback_brand = (
            (brand or {}).get("brand_name")
            or (brand or {}).get("business_name")
            or (business or {}).get("name")
        )
        return CreativeAnalysisResult(
            intent=CreativeIntent(
                intent_type="product_advertisement" if (content_type in ("ad", "advertisement") or fallback_price) else "lifestyle_engagement",
                subject_kind="physical_product" if (product or {}).get("name") else "general_topic",
                primary_goal="engage_and_convert",
                needs_on_image_text=bool(content_type in ("ad", "advertisement") or fallback_price),
                is_commercial_ad=bool(content_type in ("ad", "advertisement") or fallback_price),
                output_language=effective_lang,
            ),
            user_provided=ExtractedFacts(
                topic_or_product=fallback_topic,
                brand_name=fallback_brand,
                price=fallback_price,
                key_features=list((product or {}).get("features") or [])[:5],
            ),
            ai_assumptions=AiAssumptions(
                creative_additions=["Balanced commercial lighting and clean visual hierarchy"],
                assumptions_note="Fallback creative defaults used while keeping user prompt intact.",
            ),
            intelligence=SubjectIntelligence(
                category=(product or {}).get("category") or (business or {}).get("category") or "Social Media Post",
                emotional_hook="Clean visual storytelling aligned to user request",
                selling_or_value_points=[],
            ),
        )
