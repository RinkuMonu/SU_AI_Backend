import base64
import json
import logging
import os
import re
import io
import time
import uuid
import random
import httpx
from PIL import Image

from fastapi import HTTPException
from app.core.config import settings
from app.ai.creative_engine import (
    CreativeBrief,
    CreativePlanner,
    CreativeQualityEvaluator,
    PromptEngineer,
    QualityEvaluation,
)
from app.ai.image.generator import ImageGenerator
from app.utils.image_composer import ImageComposer

_log = logging.getLogger(__name__)

_UNSAFE_PROMPT_RE = re.compile(
    r"\b(nude|nudity|naked|nsfw|porn|pornography|xxx|sex|sexual|erotic|topless|bottomless|lingerie|bikini\s+nude|boobs|breasts|nipple|genitals|hentai|explicit|fetish|stripper|undress)\b",
    re.IGNORECASE,
)

_SFW_GUARD = (
    "strictly safe for work, brand-safe commercial photography, modest and fully clothed, "
    "no nudity, no NSFW, no explicit or suggestive content"
)


class PostGenerationService:

    def _get_ai_provider(self):
        from app.ai.factory import AIProviderFactory
        return AIProviderFactory.get_provider(preferred="openai", tier="fast")

    async def _load_reference_images(self, reference_images: list[str]) -> list[Image.Image]:
        """Loads and prepares reference images concurrently as PIL Image objects for OpenAI."""
        import asyncio

        async def _load_one(img_ref: str) -> Image.Image | None:
            if not img_ref or not isinstance(img_ref, str):
                return None
            try:
                clean_ref = img_ref.strip()
                if clean_ref.startswith("data:image/"):
                    try:
                        _, b64_part = clean_ref.split(",", 1)
                        img = Image.open(io.BytesIO(base64.b64decode(b64_part))).convert("RGB")
                        img.thumbnail((768, 768), Image.Resampling.BILINEAR)
                        return img
                    except Exception:
                        pass
                if "uploads/" in clean_ref:
                    rel_part = clean_ref.split("uploads/")[-1].split("?")[0]
                    local_path = os.path.join(os.getcwd(), "uploads", rel_part)
                    if not os.path.exists(local_path):
                        from app.services.media_store import restore_media_from_db
                        await restore_media_from_db(rel_part)
                    if os.path.exists(local_path):
                        img = Image.open(local_path).convert("RGB")
                        img.thumbnail((768, 768), Image.Resampling.BILINEAR)
                        return img

                if clean_ref.startswith("http://") or clean_ref.startswith("https://"):
                    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
                    async with httpx.AsyncClient(timeout=10.0, headers=headers) as client:
                        res = await client.get(clean_ref, follow_redirects=True)
                        if res.status_code == 200 and len(res.content) > 1000:
                            img = Image.open(io.BytesIO(res.content)).convert("RGB")
                            img.thumbnail((768, 768), Image.Resampling.BILINEAR)
                            return img
            except Exception as e:
                _log.warning(f"Failed to load reference image '{img_ref}': {e}")
            return None

        refs = list((reference_images or [])[:5])
        if not refs:
            return []
        loaded = await asyncio.gather(*[_load_one(r) for r in refs])
        return [im for im in loaded if im is not None]

    async def generate_post(
        self,
        business: dict,
        brand: dict,
        product: dict,
        platform: str,
        objective: str,
        language: str,
        additional_instruction: str | None = None,
        reference_images: list[str] | None = None,
        products: list | None = None,
        use_brand_kit: bool = False,
        manual_brand: dict | None = None,
        content_type: str = "post",
        product_images: list[str] | None = None,
        aspect_ratio: str = "1:1",
        enable_quality_eval: bool = True,
        auto_refine: bool = True,
    ) -> dict:
        if brand is None:
            brand = {}
        if business is None:
            business = {}
        if product is None:
            product = {}
        if not product and products:
            product = products[0]

        if additional_instruction and _UNSAFE_PROMPT_RE.search(additional_instruction):
            raise HTTPException(
                status_code=400,
                detail="Unsafe or explicit prompt is not allowed. Please use brand-safe commercial descriptions.",
            )

        # Combine all product and reference images
        all_refs = []
        for img in (product_images or []) + (reference_images or []):
            if img and img not in all_refs:
                all_refs.append(img)
        if product.get("image_url") and product.get("image_url") not in all_refs:
            all_refs.insert(0, product.get("image_url"))
        for pimg in product.get("images", []) or []:
            if pimg and pimg not in all_refs:
                all_refs.append(pimg)

        t_start = time.monotonic()
        pil_refs = await self._load_reference_images(all_refs)
        has_refs = len(pil_refs) > 0
        provider = self._get_ai_provider()

        # ---------------------------------------------------------------------
        # Stages 1-4 (Single Fast Call): Intent, Facts/Assumptions, Intelligence & Direction
        # ---------------------------------------------------------------------
        planner = CreativePlanner()
        analysis, direction = await planner.plan(
            provider,
            user_prompt=additional_instruction,
            requested_objective=objective,
            requested_language=language,
            content_type=content_type,
            platform=platform,
            aspect_ratio=aspect_ratio or "1:1",
            business=business,
            brand=brand,
            product=product,
            products=products,
            use_brand_kit=use_brand_kit,
            manual_brand=manual_brand,
            pil_refs=pil_refs,
        )

        parsed = {
            "headline": direction.headline,
            "caption": direction.caption,
            "call_to_action": direction.call_to_action,
            "hashtags": direction.hashtags or ["#trending", "#creative", "#brand"],
            "creative_direction": direction.creative_direction_summary,
        }
        if content_type in ["ad", "advertisement"] or analysis.intent.is_commercial_ad:
            parsed["primary_text"] = direction.primary_text or direction.caption
            parsed["description"] = direction.description or direction.creative_direction_summary

        # ---------------------------------------------------------------------
        # Stage 5 & 6: Prompt Engineering, Rendering & Quality Evaluation
        # ---------------------------------------------------------------------
        clean_type = (content_type or "post").lower()
        image_url = ""
        local_path = None
        quality_eval = QualityEvaluation(evaluated=False, score=85, passed=True)

        if clean_type == "caption" and all_refs:
            image_url = all_refs[0]
            _log.info(f"Reusing existing product image for caption: {image_url}")
        else:
            engineer = PromptEngineer()
            engineered = engineer.compile(
                analysis=analysis,
                direction=direction,
                raw_user_prompt=additional_instruction,
                aspect_ratio=aspect_ratio or "1:1",
                use_brand_kit=use_brand_kit,
                brand=brand,
                has_reference_images=has_refs,
                ref_count=len(pil_refs),
            )
            _log.info(
                f"CreativeEngine compiled prompt (intent={analysis.intent.intent_type}, "
                f"quality={engineered.recommended_quality}): {engineered.image_prompt[:200]}..."
            )

            image_gen = ImageGenerator()
            seed = random.randint(1000, 999999)
            try:
                img_res = await image_gen.generate(
                    prompt=engineered.image_prompt,
                    aspect_ratio=aspect_ratio or "1:1",
                    seed=seed,
                    pil_refs=pil_refs,
                    quality=engineered.recommended_quality,
                    pre_engineered=True,
                )
                image_url = img_res.get("image_url", "")
                local_path = img_res.get("local_path")
            except Exception as e:
                _log.error(f"Image generation failed: {e}")
                image_url = all_refs[0] if all_refs else ""

            if enable_quality_eval and image_url:
                evaluator = CreativeQualityEvaluator()
                quality_eval = await evaluator.evaluate(
                    provider,
                    image_url=image_url,
                    local_path=local_path,
                    raw_user_prompt=additional_instruction,
                    analysis=analysis,
                    direction=direction,
                )
                _log.info(
                    f"CreativeEngine Stage 6 QA: score={quality_eval.score}, "
                    f"passed={quality_eval.passed}, text_legible={quality_eval.text_legible}"
                )

                # Single targeted refinement only on severe failure and when within <30s latency budget
                elapsed_s = time.monotonic() - t_start
                if (
                    auto_refine
                    and not quality_eval.passed
                    and quality_eval.score < 68
                    and quality_eval.refinement_instruction
                    and elapsed_s < 16.0
                ):
                    refined_prompt = engineer.compile(
                        analysis=analysis,
                        direction=direction,
                        raw_user_prompt=additional_instruction,
                        aspect_ratio=aspect_ratio or "1:1",
                        use_brand_kit=use_brand_kit,
                        brand=brand,
                        has_reference_images=has_refs,
                        ref_count=len(pil_refs),
                        refinement_instruction=quality_eval.refinement_instruction,
                    )
                    retry_quality = engineered.recommended_quality
                    try:
                        retry_res = await image_gen.generate(
                            prompt=refined_prompt.image_prompt,
                            aspect_ratio=aspect_ratio or "1:1",
                            seed=random.randint(1000, 999999),
                            pil_refs=pil_refs,
                            quality=retry_quality,
                            pre_engineered=True,
                        )
                        retry_url = retry_res.get("image_url", "")
                        retry_path = retry_res.get("local_path")
                        if retry_url:
                            retry_eval = await evaluator.evaluate(
                                provider,
                                image_url=retry_url,
                                local_path=retry_path,
                                raw_user_prompt=additional_instruction,
                                analysis=analysis,
                                direction=direction,
                            )
                            retry_eval.retried = True
                            if retry_eval.score >= quality_eval.score:
                                image_url = retry_url
                                quality_eval = retry_eval
                            else:
                                quality_eval.retried = True
                    except Exception as retry_err:
                        _log.warning(f"CreativeEngine auto-refine retry skipped: {retry_err}")

        # Apply saved brand logo overlay if Brand Kit mode is active and logo is available
        logo_applied = False
        logo_unavailable = False
        if use_brand_kit and brand and any(brand.values()):
            brand_logo = brand.get("logo_url")
            if brand_logo and image_url:
                try:
                    overlay_url = await ImageComposer.apply_logo_overlay(
                        image_url_or_path=image_url,
                        logo_url_or_path=brand_logo,
                        position="top_right"
                    )
                    if overlay_url and overlay_url != image_url:
                        image_url = overlay_url
                        logo_applied = True
                except Exception as logo_err:
                    _log.warning(f"Could not apply logo overlay: {logo_err}")
            elif not brand_logo:
                logo_unavailable = True

        brief = CreativeBrief(
            intent_type=analysis.intent.intent_type,
            subject_kind=analysis.intent.subject_kind,
            category=analysis.intelligence.category,
            output_language=analysis.intent.output_language,
            user_provided=analysis.user_provided.model_dump(exclude_none=True),
            ai_assumptions=analysis.ai_assumptions.model_dump(exclude_none=True),
            selling_or_value_points=analysis.intelligence.selling_or_value_points,
            color_palette=direction.color_palette,
            visual_medium=direction.visual_medium,
            lighting_and_mood=direction.lighting_and_mood,
            composition_layout=direction.composition_layout,
            on_image_copy=direction.on_image_copy.model_dump(exclude_none=True),
            creative_direction_summary=direction.creative_direction_summary,
        )

        # Assign media URLs and metadata
        parsed["content_type"] = content_type
        parsed["detected_intent"] = analysis.intent.intent_type
        parsed["image_url"] = image_url
        parsed["media_url"] = image_url
        parsed["use_brand_kit"] = use_brand_kit
        parsed["brand_kit_applied"] = bool(use_brand_kit and brand and any(brand.values()))
        parsed["creative_brief"] = brief.model_dump()
        parsed["quality_evaluation"] = quality_eval.model_dump()

        if use_brand_kit and brand and any(brand.values()):
            parsed["brand_details"] = {
                "brand_name": brand.get("brand_name") or brand.get("business_name"),
                "primary_color": brand.get("primary_color"),
                "secondary_color": brand.get("secondary_color"),
                "accent_color": brand.get("accent_color"),
                "font": brand.get("font") or brand.get("heading_font"),
                "brand_voice": brand.get("brand_voice") or brand.get("tone"),
                "visual_style": brand.get("visual_style") or brand.get("social_style"),
                "logo_url": brand.get("logo_url"),
                "logo_applied": logo_applied,
                "logo_unavailable": logo_unavailable,
                "tagline": brand.get("tagline"),
            }
        elif not use_brand_kit and manual_brand:
            parsed["manual_branding_applied"] = True
            parsed["manual_brand"] = manual_brand

        return parsed
