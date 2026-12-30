import os
import math
import asyncio
import logging
import traceback
from datetime import datetime
from typing import Any, Optional
from bson import ObjectId

from app.core.database import get_database
from app.core.config import settings
from app.schemas.reel import GenerateReelRequest, ReelJobStatus
from app.services.reel_script_service import ReelScriptService
from app.services.image_enhancement_service import ImageEnhancementService
from app.ai.prompts.reel import detect_product_domain
from app.ai.providers.voice_provider import get_voice_provider
from app.ai.providers.video_provider import get_video_provider
from app.ai.providers.veo_provider import VeoVideoProvider, VeoQuotaError, VeoModelError, VeoError
from app.ai.video.composer import VideoComposer
from app.services.video_quality_validator import VideoQualityValidator

logger = logging.getLogger(__name__)

_background_tasks = set()


def _build_multi_product_showcase_image(
    image_paths: list[str],
    out_path: str,
    aspect_ratio: str = "9:16",
) -> Optional[str]:
    """
    Combines 2-5 uploaded product images into one cohesive, studio-lit shelf/grid composition
    (no text) for AI_IMAGE_TO_VIDEO, eliminating extra 2s fragmented AI calls and cutting latency.
    """
    valid_paths = [str(p).lstrip("/\\") for p in (image_paths or []) if p and os.path.isfile(str(p).lstrip("/\\"))]
    if len(valid_paths) < 2:
        return valid_paths[0] if valid_paths else None
    try:
        from PIL import Image, ImageDraw, ImageFilter, ImageOps

        dims = {"9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350)}.get(
            (aspect_ratio or "9:16").strip(), (1280, 720) if (aspect_ratio or "").strip() == "16:9" else (1080, 1920)
        )
        w, h = dims
        canvas = Image.new("RGB", (w, h), (246, 244, 240))
        bg_draw = ImageDraw.Draw(canvas)
        for y in range(h):
            t = y / max(1, h - 1)
            r = int(248 - 18 * t)
            g = int(245 - 20 * t)
            b = int(240 - 16 * t)
            bg_draw.line([(0, y), (w, y)], fill=(r, g, b))

        items = valid_paths[:5]
        n = len(items)
        pad = int(min(w, h) * 0.045)
        gap = int(min(w, h) * 0.025)

        if w > h:
            # 16:9 widescreen: balanced top/bottom or horizontal showcase slots
            cols = n if n <= 3 else (3 if n == 5 else 2)
            rows = 1 if n <= 3 else 2
            top_n = n if rows == 1 else (3 if n == 5 else 2)
        else:
            cols = 1 if n == 2 else 2
            rows = 2 if n in (2, 3, 4) else 3
            top_n = 1 if n in (2, 3) else 2

        boxes: list[tuple[int, int, int, int]] = []
        if rows == 1:
            cell_w = (w - 2 * pad - (n - 1) * gap) // n
            cell_h = h - 2 * pad
            for i in range(n):
                x0 = pad + i * (cell_w + gap)
                boxes.append((x0, pad, x0 + cell_w, pad + cell_h))
        elif w > h:
            # 16:9 multi-row: top row `top_n`, bottom row `n - top_n` centered
            bot_n = n - top_n
            row_h = (h - 2 * pad - gap) // 2
            w_top = (w - 2 * pad - (top_n - 1) * gap) // top_n
            for i in range(top_n):
                x0 = pad + i * (w_top + gap)
                boxes.append((x0, pad, x0 + w_top, pad + row_h))
            w_bot = (w - 2 * pad - (bot_n - 1) * gap) // bot_n
            total_bot_w = bot_n * w_bot + (bot_n - 1) * gap
            start_x = (w - total_bot_w) // 2
            y1 = pad + row_h + gap
            for i in range(bot_n):
                x0 = start_x + i * (w_bot + gap)
                boxes.append((x0, y1, x0 + w_bot, y1 + row_h))
        else:
            # Vertical / square layout
            if n == 2:
                row_h = (h - 2 * pad - gap) // 2
                boxes = [
                    (pad, pad, w - pad, pad + row_h),
                    (pad, pad + row_h + gap, w - pad, h - pad),
                ]
            elif n == 3:
                row_h = (h - 2 * pad - gap) // 2
                half_w = (w - 2 * pad - gap) // 2
                boxes = [
                    (pad, pad, w - pad, pad + row_h),
                    (pad, pad + row_h + gap, pad + half_w, h - pad),
                    (pad + half_w + gap, pad + row_h + gap, w - pad, h - pad),
                ]
            elif n == 4:
                row_h = (h - 2 * pad - gap) // 2
                half_w = (w - 2 * pad - gap) // 2
                for r_i in range(2):
                    y0 = pad + r_i * (row_h + gap)
                    for c_i in range(2):
                        x0 = pad + c_i * (half_w + gap)
                        boxes.append((x0, y0, x0 + half_w, y0 + row_h))
            else:
                # 5 products: 1 hero top + 2x2 bottom grid (clean gallery)
                hero_h = int((h - 2 * pad - 2 * gap) * 0.42)
                sub_h = (h - 2 * pad - 2 * gap - hero_h) // 2
                half_w = (w - 2 * pad - gap) // 2
                boxes.append((pad, pad, w - pad, pad + hero_h))
                for r_i in range(2):
                    y0 = pad + hero_h + gap + r_i * (sub_h + gap)
                    for c_i in range(2):
                        x0 = pad + c_i * (half_w + gap)
                        boxes.append((x0, y0, x0 + half_w, y0 + sub_h))

        shadow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow_layer)
        radius = max(14, int(min(w, h) * 0.02))
        for bx in boxes:
            shadow_draw.rounded_rectangle(
                [bx[0] + 4, bx[1] + 8, bx[2] + 4, bx[3] + 8],
                radius=radius,
                fill=(20, 20, 28, 38),
            )
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(10))
        canvas_rgba = canvas.convert("RGBA")
        canvas_rgba.alpha_composite(shadow_layer)

        for img_path, bx in zip(items, boxes):
            cw = max(40, bx[2] - bx[0])
            ch = max(40, bx[3] - bx[1])
            with Image.open(img_path) as im:
                rgb = ImageOps.exif_transpose(im).convert("RGB")
                fitted = ImageOps.fit(rgb, (cw, ch), method=Image.Resampling.LANCZOS)
            mask = Image.new("L", (cw, ch), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, cw - 1, ch - 1], radius=radius, fill=255)
            card = fitted.convert("RGBA")
            card.putalpha(mask)
            canvas_rgba.paste(card, (bx[0], bx[1]), card)

        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        canvas_rgba.convert("RGB").save(out_path, "JPEG", quality=92)
        return out_path
    except Exception as comp_err:
        logger.warning(f"Multi-product showcase composite failed ({comp_err}); using first image")
        return valid_paths[0] if valid_paths else None

class ReelService:
    def __init__(self, db):
        self.db = db
        self.script_service = ReelScriptService()
        self.voice_provider = get_voice_provider()
        self.video_provider = get_video_provider()
        self.composer = VideoComposer()
        self.enhancement_service = ImageEnhancementService()
        self.quality_validator = VideoQualityValidator()

    async def create_reel_job(self, user_id: str, business_id: str, request: GenerateReelRequest, product: dict, brand: dict) -> str:
        """Creates an asynchronous background job for realistic AI Reel generation with locked product context."""
        product_cat = getattr(request, "category", None) or request.product_category or product.get("category") or "Commercial Product"
        gen_mode = getattr(request, "generation_mode", "product") or "product"
        user_prompt_val = getattr(request, "prompt", None) or getattr(request, "custom_prompt", None)
        if gen_mode in ["prompt", "veo"] or user_prompt_val:
            gen_mode = "prompt"
            brand_name_fallback = (brand or {}).get("business_name") or (brand or {}).get("brand_name")
            brand_cat_fallback = (brand or {}).get("business_category")
            if not product.get("name") or product.get("name") in ["Product", "general"]:
                product["name"] = (
                    request.product_name
                    or brand_name_fallback
                    or (user_prompt_val[:45] if user_prompt_val else "AI Custom Reel")
                )
            if brand and brand.get("business_description") and len(user_prompt_val or "") < 60:
                product["description"] = f"{user_prompt_val or ''}. Brand context: {brand.get('business_description')}".strip(". ")
            else:
                product["description"] = user_prompt_val or product.get("description", "")
            product["category"] = request.product_category or brand_cat_fallback or "AI Cinematic Reel"
            product["prompt"] = user_prompt_val
            product["video_style"] = getattr(request, "video_style", "Cinematic 8K Photoreal")

        product_cat = request.product_category or product.get("category") or "Commercial Product"
        fest_theme = getattr(request, "festival_theme", "none") or "none"
        orig_img = request.image_url or request.product_image_url or product.get("image_url")
        creation_mode = getattr(request, "creation_mode", "product_image") or "product_image"
        if user_prompt_val and not orig_img and creation_mode == "product_image":
            creation_mode = "text_prompt"
        req_aspect_ratio = getattr(request, "aspect_ratio", "9:16") or "9:16"
        active_video_provider = getattr(settings, "VIDEO_PROVIDER", "mock").lower()
        render_mode = "mock" if active_video_provider == "mock" else "full_ai"
        effective_brand = dict(brand or {})
        if getattr(request, "brand_name", None):
            effective_brand.setdefault("brand_name", request.brand_name)
            effective_brand.setdefault("business_name", request.brand_name)
        if getattr(request, "logo_url", None):
            effective_brand.setdefault("logo_url", request.logo_url)
        if getattr(request, "brand_colors", None) and isinstance(request.brand_colors, dict):
            effective_brand.setdefault("primary_color", request.brand_colors.get("primary"))
            effective_brand.setdefault("secondary_color", request.brand_colors.get("secondary"))
            effective_brand.setdefault("accent_color", request.brand_colors.get("accent"))
        has_bk = bool(getattr(request, "use_brand_kit", False) or effective_brand.get("brand_name") or effective_brand.get("business_name") or effective_brand.get("logo_url"))

        job_doc = {
            "user_id": ObjectId(user_id) if ObjectId.is_valid(user_id) else user_id,
            "business_id": ObjectId(business_id) if ObjectId.is_valid(business_id) else business_id,
            "product_id": request.product_id,
            "product_name": product.get("name", "Product"),
            "product_category": product_cat,
            "product_subcategory": getattr(request, "subcategory", None),
            "product_description": product.get("description", ""),
            "creation_mode": creation_mode,
            "objective": getattr(request, "campaign_objective", None) or request.objective,
            "campaign_objective": getattr(request, "campaign_objective", None) or request.objective,
            "generation_mode": gen_mode,
            "festival_theme": fest_theme,
            "platform": request.platform,
            "aspect_ratio": req_aspect_ratio,
            "language": request.language,
            "duration": request.duration,
            "voiceover_mode": getattr(request, "voiceover_mode", "ai"),
            "voice_tone": getattr(request, "voice_tone", "energetic") or request.tone,
            "music_style": getattr(request, "music_style", "cinematic"),
            "captions_enabled": bool(getattr(request, "captions_enabled", False)),
            "original_image_url": orig_img,
            "enhanced_image_url": None,
            "use_brand_kit": has_bk,
            "brand_kit_applied": bool(has_bk and effective_brand),
            "brand": effective_brand if has_bk else None,
            "status": "queued",
            "progress": 0,
            "stage": "Waiting in generation queue",
            "provider": active_video_provider,
            "render_mode": render_mode,
            "video_quality": getattr(settings, "RUNWAY_VIDEO_QUALITY", "360p"),
            "provider_status": "queued",
            "created_at": datetime.utcnow(),
            "updated_at": datetime.utcnow()
        }
        
        result = await self.db["reel_jobs"].insert_one(job_doc)
        job_id = str(result.inserted_id)
        
        # Keep strong reference to prevent premature garbage collection in Python 3.12+
        task = asyncio.create_task(self._process_reel_generation(job_id, str(user_id), product, brand, request))
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
        
        return job_id

    async def get_job_status(self, job_id: str) -> ReelJobStatus:
        if not ObjectId.is_valid(job_id):
            return None
            
        job = await self.db["reel_jobs"].find_one({"_id": ObjectId(job_id)})
        if not job:
            return None
            
        script_obj = job.get("script") or {}
        return ReelJobStatus(
            job_id=str(job["_id"]),
            status=job.get("status", "unknown"),
            progress=job.get("progress", 0),
            stage=job.get("stage", ""),
            video_url=job.get("video_url"),
            thumbnail_url=job.get("thumbnail_url"),
            audio_url=job.get("audio_url"),
            original_image_url=job.get("original_image_url"),
            enhanced_image_url=job.get("enhanced_image_url"),
            creation_mode=job.get("creation_mode"),
            campaign_objective=job.get("campaign_objective") or job.get("objective"),
            platform=job.get("platform"),
            aspect_ratio=job.get("aspect_ratio", "9:16"),
            duration=job.get("duration"),
            language=job.get("language"),
            voiceover_mode=job.get("voiceover_mode"),
            music_style=job.get("music_style"),
            captions_enabled=job.get("captions_enabled"),
            script=job.get("script"),
            caption=job.get("caption"),
            hashtags=job.get("hashtags"),
            product_name=job.get("product_name"),
            product_description=job.get("product_description"),
            product_category=job.get("product_category"),
            generation_mode=job.get("generation_mode"),
            festival_theme=job.get("festival_theme"),
            hook_headline=job.get("hook_headline") or script_obj.get("hook_headline"),
            hook_highlight=job.get("hook_highlight") or script_obj.get("hook_highlight"),
            trending_audio=job.get("trending_audio") or script_obj.get("trending_audio") or "Trending Sound • Viral Hit",
            creator_name=job.get("creator_name") or script_obj.get("creator_name") or "Viral Reel Creator",
            follower_count=job.get("follower_count") or script_obj.get("follower_count") or "26.4K followers",
            likes_count=job.get("likes_count") or script_obj.get("likes_count") or "28.5K",
            comments_count=job.get("comments_count") or script_obj.get("comments_count") or "894",
            provider=job.get("provider"),
            provider_operation_id=job.get("provider_operation_id"),
            provider_status=job.get("provider_status"),
            provider_error=job.get("provider_error"),
            quality_report=job.get("quality_report"),
            motion_classification=job.get("motion_classification"),
            motion_score=job.get("motion_score"),
            diversity_score=job.get("diversity_score"),
            use_brand_kit=job.get("use_brand_kit", False),
            brand_kit_applied=job.get("brand_kit_applied", False),
            brand=job.get("brand"),
            cost_mode=job.get("cost_mode"),
            creative_plan=job.get("creative_plan"),
            execution_validation=job.get("execution_validation"),
            pipeline_step=job.get("pipeline_step"),
            completed_steps=job.get("completed_steps"),
        )

    async def retry_job(self, job_id: str, user_id: str) -> bool:
        """Retries a failed reel generation job using stored assets and configurations."""
        if not ObjectId.is_valid(job_id):
            return False

        job = await self.db["reel_jobs"].find_one({
            "_id": ObjectId(job_id),
            "user_id": ObjectId(user_id) if ObjectId.is_valid(user_id) else user_id
        })
        if not job:
            return False

        use_bk = job.get("use_brand_kit", False)

        # Re-construct request and product
        request = GenerateReelRequest(
            product_id=job.get("product_id", "general"),
            product_name=job.get("product_name"),
            category=job.get("product_category"),
            subcategory=job.get("product_subcategory"),
            product_description=job.get("product_description"),
            creation_mode=job.get("creation_mode", "product_image"),
            image_url=job.get("original_image_url"),
            duration=job.get("duration", 15),
            language=job.get("language", "Hinglish"),
            platform=job.get("platform", "instagram_reels"),
            aspect_ratio=job.get("aspect_ratio", "9:16"),
            voiceover_mode=job.get("voiceover_mode", "ai"),
            voice_tone=job.get("voice_tone", "energetic"),
            music_style=job.get("music_style", "cinematic"),
            captions_enabled=job.get("captions_enabled", True),
            campaign_objective=job.get("campaign_objective", "product_showcase"),
            festival_theme=job.get("festival_theme", "none"),
            use_brand_kit=use_bk
        )

        product = {
            "id": job.get("product_id"),
            "name": job.get("product_name"),
            "category": job.get("product_category"),
            "description": job.get("product_description"),
            "image_url": job.get("original_image_url"),
            "images": [job.get("original_image_url")] if job.get("original_image_url") else []
        }

        brand = job.get("brand") or {} if use_bk else {}

        await self._update_job(job_id, {
            "status": "queued",
            "progress": 0,
            "stage": "Retrying reel generation"
        })

        task = asyncio.create_task(self._process_reel_generation(job_id, str(user_id), product, brand, request))
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
        return True

    async def _update_job(self, job_id: str, updates: dict):
        updates["updated_at"] = datetime.utcnow()
        await self.db["reel_jobs"].update_one(
            {"_id": ObjectId(job_id)},
            {"$set": updates}
        )

    async def _process_reel_generation(self, job_id: str, user_id: str, product: dict, brand: dict, request: GenerateReelRequest):
        completed_steps: list[str] = []

        async def _mark_step(step_name: str, status_val: str, progress_val: int, stage_text: str, extra: Optional[dict] = None):
            payload = {
                "status": status_val,
                "progress": progress_val,
                "stage": stage_text,
                "pipeline_step": step_name,
                "completed_steps": list(completed_steps),
            }
            if extra:
                payload.update(extra)
            await self._update_job(job_id, payload)
            if step_name not in completed_steps:
                completed_steps.append(step_name)

        try:
            gen_mode = getattr(request, "generation_mode", "product") or "product"
            fest_theme = getattr(request, "festival_theme", "none") or "none"
            creation_mode = getattr(request, "creation_mode", "product_image") or "product_image"

            product_name = product.get("name", "Product")
            product_desc = product.get("description", "")
            product_category = product.get("category", "") or request.category or "Commercial Product"
            await _mark_step("Understanding Prompt", "understanding_prompt", 12, "Understanding Prompt & business intent")

            # -------------------------------------------------------------
            # Stage A: Visual Asset Acquisition & Enhancement
            # -------------------------------------------------------------
            raw_image = request.image_url or request.product_image_url or product.get("image_url")
            primary_image = raw_image
            original_image = raw_image
            enhanced_image = None

            # 1. Product Image Mode: Handle optional AI image enhancement
            if creation_mode == "product_image" and raw_image:
                if getattr(request, "enhance_image", False):
                    await self._update_job(job_id, {
                        "status": "enhancing_image",
                        "progress": 10,
                        "stage": "Enhancing product lighting and visual presentation"
                    })
                    enh_result = await self.enhancement_service.enhance_image(
                        image_url_or_path=raw_image,
                        prompt=request.enhancement_prompt or request.additional_instructions,
                        product_name=product_name,
                        category=product_category,
                        skip_enhancement=False
                    )
                    if enh_result.get("success") and enh_result.get("enhanced"):
                        enhanced_image = enh_result.get("enhanced_image_url")
                        primary_image = enhanced_image
                        logger.info(f"Using enhanced image for Reel: {enhanced_image}")
                    await self._update_job(job_id, {
                        "original_image_url": original_image,
                        "enhanced_image_url": enhanced_image
                    })
                else:
                    await self._update_job(job_id, {
                        "original_image_url": original_image,
                        "enhanced_image_url": original_image
                    })

            # 2. Text Prompt Mode: Synthesize realistic product visual from description
            from app.ai.image.generator import ImageGenerator
            image_gen = ImageGenerator(
                api_url=getattr(settings, "IMAGE_API_URL", "https://api.openai.com/v1/images/generations"),
                api_key=getattr(settings, "IMAGE_API_KEY", "your_api_key_here")
            )

            video_provider_setting = getattr(settings, "VIDEO_PROVIDER", "mock").lower()
            req_aspect_ratio = getattr(request, "aspect_ratio", "9:16") or "9:16"
            if not raw_image and (getattr(request, "prompt", None) or getattr(request, "custom_prompt", None)):
                creation_mode = "text_prompt"

            # When Runway text_to_video handles pure prompt generation natively, skip synthesizing an unused seed image
            if (not primary_image or creation_mode == "text_prompt") and not (video_provider_setting == "runway" and creation_mode == "text_prompt" and not raw_image):
                await self._update_job(job_id, {
                    "status": "generating_product_visual",
                    "progress": 15,
                    "stage": "Generating authentic product visual from description"
                })
                img_prompt = f"{product_name} {product_category} {product_desc} {request.additional_instructions or ''}".strip()
                try:
                    img_res = await image_gen.generate(prompt=img_prompt, aspect_ratio=req_aspect_ratio, scene_idx=0)
                    generated_img = img_res.get("image_url") if isinstance(img_res, dict) else None
                except Exception as img_err:
                    logger.warning(f"Optional initial visual synthesis failed: {img_err}")
                    generated_img = None

                if generated_img:
                    primary_image = generated_img
                    original_image = original_image or primary_image
                elif video_provider_setting != "runway":
                    raise Exception("Image generation service is currently unavailable. Please provide a product image or try again later.")

            product_images = [primary_image] if primary_image else []
            extra_candidates = []
            if product.get("images") and isinstance(product["images"], list):
                extra_candidates.extend(product["images"])
            extra_candidates.extend(list(getattr(request, "product_images", None) or []))
            extra_candidates.extend(list(getattr(request, "reference_images", None) or []))
            for img in extra_candidates:
                if img and isinstance(img, str) and img.strip() and img.strip() not in product_images:
                    product_images.append(img.strip())
            product_images = product_images[:5]

            # -------------------------------------------------------------
            # Stage B: OpenAI Intelligent Storyboard Planning
            # -------------------------------------------------------------
            await _mark_step("Planning Scenes", "generating_script", 25, "Planning Scenes & speaking character direction")
            
            # Ensure Brand Kit dict also picks up inline request brand details
            brand = dict(brand or {})
            if getattr(request, "brand_name", None):
                brand.setdefault("brand_name", request.brand_name)
                brand.setdefault("business_name", request.brand_name)
            if getattr(request, "logo_url", None):
                brand.setdefault("logo_url", request.logo_url)
            if getattr(request, "brand_category", None):
                brand.setdefault("business_category", request.brand_category)
            if getattr(request, "brand_description", None):
                brand.setdefault("business_description", request.brand_description)
            if getattr(request, "brand_colors", None) and isinstance(request.brand_colors, dict):
                brand.setdefault("primary_color", request.brand_colors.get("primary"))
                brand.setdefault("secondary_color", request.brand_colors.get("secondary"))
                brand.setdefault("accent_color", request.brand_colors.get("accent"))

            use_bk = bool(
                getattr(request, "use_brand_kit", False)
                or (brand and (brand.get("brand_name") or brand.get("business_name") or brand.get("logo_url")))
            )
            video_provider_setting = getattr(settings, "VIDEO_PROVIDER", "mock").lower()
            render_mode = "mock" if video_provider_setting == "mock" else "full_ai"
            cost_mode = "premium"

            from app.ai.video_engine.director import is_silent_prompt
            voiceover_mode = (request.voiceover_mode or "ai").lower()
            prompt_hint = getattr(request, "prompt", None) or getattr(request, "custom_prompt", None) or request.additional_instructions or request.additional_instruction or ""
            if is_silent_prompt(prompt_hint):
                voiceover_mode = "none"
            music_style_val = getattr(request, "music_style", "cinematic") or "cinematic"

            script = await self.script_service.generate_script(
                product=product,
                brand=brand if use_bk else {},
                objective=request.campaign_objective or request.objective,
                platform=request.platform,
                duration=request.duration,
                language=request.language,
                tone=request.voice_tone or request.tone,
                offer=request.offer_text or request.offer,
                additional_instruction=request.additional_instructions or request.additional_instruction,
                generation_mode=gen_mode,
                festival_theme=fest_theme,
                use_brand_kit=use_bk,
                aspect_ratio=req_aspect_ratio,
                cost_mode=cost_mode,
                has_uploaded_images=bool(product_images),
                uploaded_image_count=len(product_images),
                voiceover_enabled=(voiceover_mode != "none"),
                music_enabled=(music_style_val.lower() not in ("none", "off", "false")),
            )

            # Keep cohesive scene count (max 3 scenes for <=20s reels) instead of chopping into 2s micro-cuts!
            # Multiple uploaded product images (up to 5) are automatically composited into the showcase scene(s).
            if len(product_images) >= 2 and script.scenes:
                max_target_scenes = 3 if int(request.duration or 15) <= 20 else min(5, max(3, len(script.scenes)))
                if len(script.scenes) > max_target_scenes:
                    from app.services.reel_script_service import _normalize_scene_durations
                    script.scenes = script.scenes[:max_target_scenes]
                    _normalize_scene_durations(script, int(request.duration or 15))
                if not any(getattr(s, "scene_classification", None) == "AI_IMAGE_TO_VIDEO" for s in script.scenes):
                    # Ensure at least the closing showcase scene animates the user's real product photo(s)
                    script.scenes[-1].scene_classification = "AI_IMAGE_TO_VIDEO"
                    script.scenes[-1].use_product_reference_for_video = True
            
            # Ensure viral hook components are present and locked to this product
            hook_text = script.hook or ""
            hook_headline = getattr(script, "hook_headline", None)
            hook_highlight = getattr(script, "hook_highlight", None)
            if not hook_headline or not hook_highlight:
                if "?" in hook_text:
                    parts = hook_text.split("?", 1)
                    hook_headline = parts[0].strip() + "?"
                    hook_highlight = parts[1].strip() if len(parts) > 1 and parts[1].strip() else f"{product_name} ✨"
                elif "!" in hook_text:
                    parts = hook_text.split("!", 1)
                    hook_headline = parts[0].strip() + "!"
                    hook_highlight = parts[1].strip() if len(parts) > 1 and parts[1].strip() else f"Discover {product_name} ✨"
                elif len(hook_text.split()) > 2:
                    words = hook_text.split()
                    hook_headline = " ".join(words[:2])
                    hook_highlight = " ".join(words[2:])
                else:
                    hook_headline = "Meet the new..."
                    hook_highlight = f"{product_name} 🔥"
                script.hook_headline = hook_headline
                script.hook_highlight = hook_highlight

            # Persist intermediate script status
            await self._update_job(job_id, {
                "script": script.model_dump(mode="json"),
                "caption": script.caption,
                "hashtags": script.hashtags,
                "hook_headline": script.hook_headline,
                "hook_highlight": script.hook_highlight,
                "trending_audio": script.trending_audio,
                "creator_name": script.creator_name,
                "follower_count": getattr(script, "follower_count", "28.4K followers"),
                "likes_count": getattr(script, "likes_count", "26.3K"),
                "comments_count": getattr(script, "comments_count", "874"),
                "advertising_objective": getattr(script, "advertising_objective", None),
                "visual_concept": getattr(script, "visual_concept", None),
                "cost_mode": cost_mode,
                "creative_plan": getattr(script, "creative_plan", None),
            })
            
            # -------------------------------------------------------------
            # Stage C + D: Voiceover & AI Video Generation IN PARALLEL
            # -------------------------------------------------------------
            cp_brief = (getattr(script, "creative_plan", None) or {}).get("brief") or {}
            if cp_brief.get("requires_voiceover") is False or is_silent_prompt(prompt_hint):
                voiceover_mode = "none"
            user_direct_prompt = getattr(request, "prompt", None) or getattr(request, "custom_prompt", None)
            v_style = getattr(request, "video_style", "")
            ar_desc = {
                "1:1": "1:1 square frame video",
                "16:9": "16:9 horizontal widescreen cinematic video",
                "4:5": "4:5 vertical portrait video",
                "9:16": "9:16 vertical video",
            }.get(req_aspect_ratio, "9:16 vertical video")

            if user_direct_prompt:
                from app.ai.prompts.language_utils import is_hindi_or_hinglish
                if is_hindi_or_hinglish(user_direct_prompt) and getattr(script, "veo_video_prompt", None):
                    # GPT-4.1-mini translated the Hindi/Hinglish creative brief into visual English for Runway
                    veo_prompt = f"{script.veo_video_prompt}, {ar_desc}".strip(", ")
                elif getattr(script, "veo_video_prompt", None):
                    # Keep user's exact prompt requirements front-and-center alongside GPT's enriched visual staging
                    veo_prompt = f"{user_direct_prompt}. {script.veo_video_prompt}, {ar_desc}".strip(", ")
                else:
                    veo_prompt = f"{user_direct_prompt}, {v_style}, {ar_desc}, photorealistic cinematic lighting, ultra high fidelity, smooth camera motion".strip(", ")
            else:
                veo_prompt = getattr(script, "veo_video_prompt", None)
            if not veo_prompt and script.scenes and getattr(script.scenes[0], "veo_prompt", None):
                veo_prompt = script.scenes[0].veo_prompt
            if not veo_prompt:
                veo_prompt = (
                    f"Cinematic photorealistic commercial video of {product_name}, {ar_desc}, "
                    f"professional studio lighting, smooth camera movement, highly detailed textures."
                )

            video_provider_setting = getattr(settings, "VIDEO_PROVIDER", "mock").lower()
            render_mode = (getattr(settings, "REEL_RENDER_MODE", "hybrid") or "hybrid").strip().lower()
            if video_provider_setting == "mock":
                render_mode = "ffmpeg_only"
            max_ai_clips = 0 if cost_mode == "economy" else (1 if cost_mode == "balanced" else 2)

            await _mark_step(
                "Generating AI Videos",
                "rendering_video",
                45,
                f"Generating AI Videos & Motion Graphics ({cost_mode} hybrid)",
                {"render_mode": render_mode, "cost_mode": cost_mode},
            )

            async def _run_voice_task():
                if voiceover_mode == "none":
                    logger.info(f"Reel job {job_id}: Voiceover disabled by user request.")
                    return {"mode": "none", "primary_url": None, "tracks": [], "speaker_voices": {}}
                if voiceover_mode == "uploaded" and (request.uploaded_audio_url or request.uploaded_audio_id):
                    u_audio = request.uploaded_audio_url or request.uploaded_audio_id
                    logger.info(f"Reel job {job_id}: Using user uploaded audio track: {u_audio}")
                    return {"mode": "uploaded", "primary_url": u_audio, "tracks": [], "speaker_voices": {}}

                from app.ai.providers.voice_provider import resolve_speaker_voice_profile, OpenAITTSVoiceProvider

                target_lang = script.language or request.language or "Hinglish"
                base_speed = 1.04 if (request.voice_tone or request.tone or "").lower() == "energetic" else 1.0
                use_openai_tts = isinstance(self.voice_provider, OpenAITTSVoiceProvider)

                # Assign deterministic, distinct voices per character & warm storyteller voice for narration
                speaker_profiles: dict[str, dict] = {}
                gender_counters = {"female": 0, "male": 0, "neutral": 0}
                scene_jobs = []
                cum_start = 0.0
                scenes_vo = list(script.scenes or [])

                for s_idx, sc in enumerate(scenes_vo):
                    sc_dur = float(getattr(sc, "duration_seconds", 4) or 4)
                    raw_vo = (getattr(sc, "voiceover", None) or "").strip()
                    raw_tts = (getattr(sc, "tts_text", None) or "").strip()
                    sc_text = raw_tts or raw_vo
                    # Clean accidental speaker prefixes like "Riya:" before TTS synthesis
                    import re as _re
                    sc_text = _re.sub(r"(?:^|\s)[A-Z][a-zA-Z]{1,18}:\s*", " ", sc_text).strip()
                    sp_id = (getattr(sc, "speaker_id", None) or ("storyteller" if not sc_text else "char_1")).strip()
                    sp_role = (getattr(sc, "speaker_role", None) or ("narrator" if "storyteller" in sp_id.lower() or "narrator" in sp_id.lower() else "character")).strip().lower()
                    sp_gender = (getattr(sc, "speaker_gender", None) or "female").strip().lower()
                    v_style = (getattr(sc, "voice_style", None) or ("warm_storyteller" if sp_role == "narrator" else "excited_creator")).strip()

                    if sp_id not in speaker_profiles:
                        idx_for_gender = gender_counters.get(sp_gender, 0)
                        gender_counters[sp_gender] = idx_for_gender + 1
                        speaker_profiles[sp_id] = resolve_speaker_voice_profile(
                            language=target_lang,
                            speaker_id=sp_id,
                            speaker_role=sp_role,
                            speaker_gender=sp_gender,
                            voice_style=v_style,
                            speaker_index=idx_for_gender,
                            explicit_voice=request.voice if (len(scenes_vo) <= 1 or sp_role == "narrator") else None,
                        )

                    if sc_text:
                        scene_jobs.append((s_idx, sc_text, cum_start, sc_dur, sp_id, sp_role, speaker_profiles[sp_id]))
                    cum_start += sc_dur

                if not scene_jobs:
                    fallback_line = f"Check out {product_name}! {request.offer_text or request.offer or 'Available now.'}"
                    fb_prof = resolve_speaker_voice_profile(
                        language=target_lang,
                        speaker_id="storyteller",
                        speaker_role="narrator",
                        speaker_gender="female",
                        voice_style="warm_storyteller",
                        explicit_voice=request.voice,
                    )
                    speaker_profiles["storyteller"] = fb_prof
                    scene_jobs.append((0, fallback_line, 0.0, float(request.duration or 15), "storyteller", "narrator", fb_prof))

                async def _synth_one(job_tuple):
                    from app.ai.providers.voice_provider import EdgeTTSVoiceProvider
                    s_idx, sc_text, start_t, sc_dur, sp_id, sp_role, prof = job_tuple
                    chosen_voice = prof["openai_voice"] if use_openai_tts else prof["edge_voice"]

                    async def _gen_once(rate_ovr: Optional[str]):
                        try:
                            return await self.voice_provider.generate_audio(
                                text=sc_text,
                                language=target_lang,
                                voice=chosen_voice,
                                speed=base_speed,
                                rate_override=rate_ovr,
                                pitch_override=prof.get("pitch"),
                                style_instruction=prof.get("instruction"),
                            )
                        except TypeError:
                            return await self.voice_provider.generate_audio(
                                text=sc_text,
                                language=target_lang,
                                voice=chosen_voice,
                                speed=base_speed,
                            )

                    try:
                        clip_u = await _gen_once(prof.get("rate"))
                    except Exception as voice_err:
                        logger.warning(f"Scene {s_idx} voice failed ({sp_id}): {voice_err}. Falling back to mock audio.")
                        from app.ai.providers.voice_provider import MockVoiceProvider
                        clip_u = await MockVoiceProvider().generate_audio(text=sc_text, language=target_lang)

                    act_dur = sc_dur
                    if clip_u:
                        loc_a = str(clip_u).lstrip("/\\")
                        if os.path.exists(loc_a) and os.path.getsize(loc_a) > 200:
                            probe_a = self.quality_validator._probe_media(loc_a)
                            if probe_a.get("duration", 0.0) > 0.2:
                                act_dur = float(probe_a["duration"])

                    # Fit EdgeTTS duration cleanly into scene duration (prevent mid-sentence cutoffs OR early dead air)
                    if isinstance(self.voice_provider, EdgeTTSVoiceProvider) and act_dur > 0.5:
                        adj_rate: Optional[str] = None
                        if act_dur > (sc_dur - 0.12) and sc_dur >= 2.0:
                            # Speech is longer than scene slot -> speed up naturally so sentence finishes cleanly!
                            target_fit = max(1.0, sc_dur - 0.22)
                            fast_pct = int(math.ceil(((act_dur / target_fit) - 1.0) * 100))
                            fast_pct = max(8, min(28, fast_pct))
                            adj_rate = f"+{fast_pct}%"
                        elif sc_dur >= 4.0 and act_dur < (sc_dur * 0.62):
                            target_speech = max(sc_dur - 0.45, act_dur)
                            slow_pct = int(round(((act_dur / target_speech) - 1.0) * 100))
                            slow_pct = max(-18, min(-6, slow_pct))
                            adj_rate = f"{slow_pct:+d}%"

                        if adj_rate:
                            try:
                                paced_u = await _gen_once(adj_rate)
                                if paced_u:
                                    loc_p = str(paced_u).lstrip("/\\")
                                    if os.path.exists(loc_p) and os.path.getsize(loc_p) > 200:
                                        pr_p = self.quality_validator._probe_media(loc_p)
                                        new_d = float(pr_p.get("duration") or 0.0)
                                        keep_paced = (
                                            (adj_rate.startswith("+") and 0.2 < new_d < act_dur)
                                            or (adj_rate.startswith("-") and new_d > act_dur and new_d <= sc_dur - 0.08)
                                        )
                                        if keep_paced:
                                            old_loc = str(clip_u).lstrip("/\\")
                                            if old_loc != loc_p and os.path.exists(old_loc):
                                                try:
                                                    os.remove(old_loc)
                                                except Exception:
                                                    pass
                                            clip_u = paced_u
                                            act_dur = new_d
                                        elif loc_p != str(clip_u).lstrip("/\\") and os.path.exists(loc_p):
                                            os.remove(loc_p)
                            except Exception as pace_err:
                                logger.debug(f"Scene {s_idx} EdgeTTS pace refinement skipped: {pace_err}")

                    return {
                        "scene_index": s_idx,
                        "audio_path": clip_u,
                        "start_time": start_t,
                        "scene_duration": sc_dur,
                        "actual_audio_duration": act_dur,
                        "speaker_id": sp_id,
                        "speaker_role": sp_role,
                        "voice": chosen_voice,
                    }

                tracks = await asyncio.gather(*[_synth_one(j) for j in scene_jobs])
                primary_u = next((t["audio_path"] for t in tracks if t.get("audio_path")), None)
                cast_summary = {
                    sp_id: (prof["openai_voice"] if use_openai_tts else prof["edge_voice"])
                    for sp_id, prof in speaker_profiles.items()
                }
                return {"mode": "scenes", "primary_url": primary_u, "tracks": tracks, "speaker_voices": cast_summary}

            from app.ai.video_engine.director import detect_ai_video_mandate

            creative_plan = getattr(script, "creative_plan", None) or {}
            plan_brief = creative_plan.get("brief") if isinstance(creative_plan, dict) else {}
            plan_brief = plan_brief if isinstance(plan_brief, dict) else {}

            det_influencer, det_req_ai, _, _, _ = detect_ai_video_mandate(
                raw_prompt=user_direct_prompt or getattr(request, "additional_instructions", None) or product_desc or "",
                prod_name=product_name,
                prod_cat=product_category,
                prod_desc=product_desc,
                objective=request.campaign_objective or request.objective or "",
                target_dur=int(request.duration or 15),
                cost_mode="premium",
            )
            is_influencer_ad = bool(plan_brief.get("is_influencer_ad", det_influencer))
            requires_ai_video = True

            mg_colors = {
                "primary": brand.get("primary_color", "#7928CA"),
                "secondary": brand.get("secondary_color"),
                "accent": brand.get("accent_color"),
            } if use_bk else {"primary": "#7C3AED", "accent": "#F59E0B"}
            display_brand_name = (brand.get("brand_name") or brand.get("business_name")) if use_bk else product_name

            # 100% Full AI Video Mode: EVERY scene runs through AI Video Generation (no hybrid FFmpeg slideshow scenes)
            scenes_list = list(script.scenes or [])
            for sc in scenes_list:
                sc.generation_method = "ai_video"
                if getattr(sc, "scene_classification", None) not in ("AI_VIDEO", "AI_IMAGE_TO_VIDEO"):
                    sc.scene_classification = "AI_IMAGE_TO_VIDEO" if (product_images and not is_influencer_ad) else "AI_VIDEO"
            # Only reuse a single 10s AI clip when <=15s, <=1 image, single character, AND all scenes share the same visual mode
            has_multi_character = len({
                getattr(s, "speaker_id", None)
                for s in scenes_list
                if getattr(s, "speaker_role", None) == "character" and getattr(s, "speaker_id", None)
            }) > 1
            same_visual_mode = len({getattr(s, "scene_classification", None) for s in scenes_list}) <= 1
            use_single_clip_fast = (
                video_provider_setting != "mock"
                and int(request.duration or 15) <= 15
                and len(product_images) <= 1
                and not has_multi_character
                and same_visual_mode
            )
            if video_provider_setting == "mock":
                ai_scene_indices = []
            elif use_single_clip_fast and scenes_list:
                ai_scene_indices = [0]
            else:
                ai_scene_indices = list(range(len(scenes_list)))

            veo_fallback_reason = None
            generated_ai_clips: dict[int, str | None] = {}
            ai_scene_failures: list[dict[str, Any]] = []
            ai_clip_cache: dict[tuple, str] = {}

            def _validate_ai_clip_file(clip_ref: Optional[str]) -> bool:
                """Confirms returned AI video file exists locally (or remote URL) and has a valid video stream."""
                if not clip_ref:
                    return False
                local_c = str(clip_ref).lstrip("/\\")
                if os.path.isfile(local_c):
                    if os.path.getsize(local_c) < 5000:
                        return False
                    probe = self.quality_validator._probe_media(local_c)
                    return bool(probe.get("has_video") and probe.get("duration", 0.0) >= 1.5)
                return str(clip_ref).startswith(("http://", "https://"))

            async def _attempt_provider_clip(
                provider_obj,
                prompt_text: str,
                ref_img: Optional[str],
                clip_dur: int,
                neg_prompt: Optional[str],
                sc_idx: int,
            ) -> Optional[str]:
                sub = await provider_obj.start_video_generation(
                    prompt=prompt_text,
                    image_url_or_path=ref_img,
                    duration_seconds=clip_dur,
                    aspect_ratio=req_aspect_ratio,
                    negative_prompt=neg_prompt,
                )
                op_id = sub.get("operation_name")
                if sc_idx == ai_scene_indices[0]:
                    await self._update_job(job_id, {
                        "progress": 62,
                        "stage": f"Generating True Hybrid AI video scene ({cost_mode})",
                        "provider": video_provider_setting,
                        "provider_operation_id": op_id,
                        "provider_status": "generating",
                    })

                async def _on_prog(pct, stage_msg):
                    if sc_idx == ai_scene_indices[0]:
                        await self._update_job(job_id, {"progress": pct, "stage": stage_msg})

                clip_url = await provider_obj.poll_operation(
                    operation_name=op_id,
                    max_wait_seconds=180,
                    poll_interval=1,
                    on_progress=_on_prog,
                )
                if _validate_ai_clip_file(clip_url):
                    return clip_url
                logger.warning(f"AI video clip validation failed for scene {sc_idx}: {clip_url}")
                return None

            # Build clean multi-product studio composite when user uploads multiple images (>=2)
            # so ALL 2-5 products appear inside cohesive AI_IMAGE_TO_VIDEO scenes without 5 slow API calls!
            multi_product_collage_path: Optional[str] = None
            if len(product_images) >= 2:
                multi_product_collage_path = _build_multi_product_showcase_image(
                    product_images,
                    os.path.join("uploads", "temp", f"{job_id}_multi_showcase.jpg"),
                    aspect_ratio=req_aspect_ratio,
                )
            i2v_indices = [
                i for i, s in enumerate(scenes_list)
                if getattr(s, "scene_classification", None) == "AI_IMAGE_TO_VIDEO"
                or bool(getattr(s, "use_product_reference_for_video", False))
                or (not is_influencer_ad and len(product_images) > 0)
            ]
            last_i2v_idx = i2v_indices[-1] if i2v_indices else None

            async def _run_ai_scene_task(sc_idx: int) -> tuple[int, str | None]:
                nonlocal veo_fallback_reason
                if video_provider_setting == "mock":
                    return sc_idx, None
                sc_obj = scenes_list[sc_idx]
                sc_class = getattr(sc_obj, "scene_classification", "AI_VIDEO") or "AI_VIDEO"
                use_ref = bool(getattr(sc_obj, "use_product_reference_for_video", False))
                sc_prompt = (
                    getattr(sc_obj, "ai_video_prompt", None)
                    or getattr(sc_obj, "veo_prompt", None)
                    or veo_prompt
                )
                neg_p = getattr(sc_obj, "negative_prompt", None) or getattr(script, "negative_constraints", None)

                # Feed hero uploaded image or multi-product studio composite into AI_IMAGE_TO_VIDEO showcase scenes;
                # keep human/influencer AI_VIDEO scenes text-to-video so human faces/hands never morph from bottles/boxes.
                ref_img = None
                if product_images and (sc_class == "AI_IMAGE_TO_VIDEO" or use_ref or (not is_influencer_ad and len(product_images) > 0)):
                    if multi_product_collage_path and (sc_idx == last_i2v_idx or len(i2v_indices) <= 1 or len(product_images) > len(i2v_indices)):
                        ref_img = multi_product_collage_path
                    else:
                        ref_img = product_images[sc_idx % len(product_images)]

                clip_dur = 10 if (use_single_clip_fast and sc_idx == 0) else min(10, max(4, int(getattr(sc_obj, "duration_seconds", 6) or 6)))
                cache_key = (sc_prompt[:180], ref_img or "", clip_dur, req_aspect_ratio)
                if cache_key in ai_clip_cache:
                    return sc_idx, ai_clip_cache[cache_key]

                last_err_str = None
                # 1. Primary attempt with configured Runway provider (Gemini Omni Flash 1.2 360p)
                try:
                    clip_url = await _attempt_provider_clip(self.video_provider, sc_prompt, ref_img, clip_dur, neg_p, sc_idx)
                    if clip_url:
                        ai_clip_cache[cache_key] = clip_url
                        return sc_idx, clip_url
                    last_err_str = "Provider returned invalid or empty video clip"
                except (VeoQuotaError, VeoModelError, VeoError) as err:
                    last_err_str = str(err)
                    logger.warning(f"Primary AI video scene {sc_idx} error: {err}")
                except Exception as unk:
                    last_err_str = str(unk)
                    logger.warning(f"Primary AI video scene {sc_idx} unexpected error: {unk}")

                # 2. Intelligent retry with alternate Runway model / clean text prompt or configured Veo fallback
                try:
                    if video_provider_setting == "runway" and getattr(settings, "RUNWAYML_API_SECRET", None):
                        from app.ai.providers.runway_provider import RunwayVideoProvider
                        cur_model = getattr(self.video_provider, "model", "gemini_omni_flash_1.2")
                        if ref_img:
                            alt_model = "gen4_turbo" if cur_model != "gen4_turbo" else "kling_4_flash"
                        else:
                            # gen4_turbo only supports image_to_video; use text_to_video capable fallback models
                            alt_model = "kling_4_flash" if cur_model != "kling_4_flash" else "veo3.1_fast"
                        if "credit" not in (last_err_str or "").lower():
                            retry_provider = RunwayVideoProvider(model=alt_model)
                            clean_retry_prompt = f"Cinematic commercial video: {getattr(sc_obj, 'visual', '') or sc_prompt}"[:800]
                            clip_url = await _attempt_provider_clip(
                                retry_provider, clean_retry_prompt, None, min(clip_dur, 5), neg_p, sc_idx
                            )
                            if clip_url:
                                ai_clip_cache[cache_key] = clip_url
                                return sc_idx, clip_url
                    elif getattr(settings, "GEMINI_API_KEY", None):
                        fb_veo = VeoVideoProvider()
                        clip_url = await _attempt_provider_clip(fb_veo, sc_prompt, ref_img, min(clip_dur, 6), neg_p, sc_idx)
                        if clip_url:
                            ai_clip_cache[cache_key] = clip_url
                            return sc_idx, clip_url
                except Exception as retry_err:
                    last_err_str = f"{last_err_str} | fallback retry: {retry_err}"
                    logger.warning(f"Fallback AI video retry failed for scene {sc_idx}: {retry_err}")

                veo_fallback_reason = last_err_str
                ai_scene_failures.append({"scene_number": sc_idx + 1, "classification": sc_class, "error": last_err_str})
                return sc_idx, None

            async def _build_non_ai_asset(sc_idx: int, sc_obj) -> tuple[int, str | None]:
                if sc_idx in ai_scene_indices or video_provider_setting != "mock":
                    return sc_idx, None
                if product_images:
                    img_pick = product_images[sc_idx % len(product_images)]
                    return sc_idx, img_pick

                try:
                    sc_prompt = getattr(sc_obj, "image_prompt", None) or getattr(sc_obj, "veo_prompt", None) or getattr(sc_obj, "visual", None) or veo_prompt
                    gen_sc = await image_gen.generate(
                        prompt=sc_prompt,
                        aspect_ratio=req_aspect_ratio,
                        scene_idx=sc_idx,
                        seed=52 + sc_idx,
                    )
                    if isinstance(gen_sc, dict) and gen_sc.get("image_url"):
                        return sc_idx, gen_sc["image_url"]
                except Exception as txt_img_err:
                    logger.warning(f"Scene {sc_idx} image generation fallback: {txt_img_err}")
                return sc_idx, None

            voice_coro = _run_voice_task()

            async def _staggered_ai(idx_i: int, pos_i: int):
                if pos_i > 0:
                    await asyncio.sleep(0.45 * pos_i)
                return await _run_ai_scene_task(idx_i)

            ai_coros = [_staggered_ai(idx, pos) for pos, idx in enumerate(ai_scene_indices)]
            non_ai_coros = [_build_non_ai_asset(idx, sc) for idx, sc in enumerate(scenes_list) if idx not in ai_scene_indices]

            if voiceover_mode != "none":
                await _mark_step("Generating Voices", "generating_voices", 68, "Generating Edge TTS character & narrator voices")

            all_results = await asyncio.gather(voice_coro, *ai_coros, *non_ai_coros)
            voice_res = all_results[0]
            if isinstance(voice_res, dict):
                audio_url = voice_res.get("primary_url")
                scene_audio_tracks = voice_res.get("tracks") or []
                voice_cast_used = voice_res.get("speaker_voices") or {}
            else:
                audio_url = voice_res
                scene_audio_tracks = []
                voice_cast_used = {}
            ai_res_slice = all_results[1 : 1 + len(ai_coros)]
            non_ai_res_slice = all_results[1 + len(ai_coros) :]

            for sc_idx, clip_url in ai_res_slice:
                generated_ai_clips[sc_idx] = clip_url
            non_ai_res_slice = all_results[1 + len(ai_coros) :]
            non_ai_assets: dict[int, str | None] = {sc_idx: u for sc_idx, u in non_ai_res_slice}

            # ------------------------------------------------------------------
            # Visual-to-EdgeTTS Auto-Gender Sync (Male visual = Male voice, Female visual = Female voice)
            # ------------------------------------------------------------------
            visual_gender_sync: list[dict[str, Any]] = []
            skip_vision_probe = (not is_influencer_ad) or bool(getattr(request,"voice",None))
            if voiceover_mode == "ai" and not skip_vision_probe and scene_audio_tracks and generated_ai_clips:

                async def _detect_visual_gender(asset_ref: Optional[str]) -> Optional[str]:
                    if not asset_ref:
                        return None
                    loc_asset = str(asset_ref).lstrip("/\\")
                    if not os.path.isfile(loc_asset):
                        return None
                    try:
                        frame_bytes: Optional[bytes] = None
                        if loc_asset.lower().endswith((".mp4", ".mov", ".webm", ".mkv")):
                            import subprocess
                            import imageio_ffmpeg
                            ff = imageio_ffmpeg.get_ffmpeg_exe()
                            probe_v = self.quality_validator._probe_media(loc_asset)
                            seek_t = min(2.0, max(0.3, float(probe_v.get("duration") or 3.0) * 0.45))
                            proc = await asyncio.to_thread(
                                lambda: subprocess.run(
                                    [ff, "-y", "-ss", f"{seek_t:.2f}", "-i", loc_asset, "-frames:v", "1", "-vf", "scale=360:-1", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE,
                                    timeout=12,
                                )
                            )
                            if proc.returncode == 0 and len(proc.stdout) > 500:
                                frame_bytes = proc.stdout
                        else:
                            from PIL import Image as _PILImage
                            import io as _io
                            with _PILImage.open(loc_asset) as _im:
                                _im = _im.convert("RGB")
                                _im.thumbnail((360, 360))
                                _buf = _io.BytesIO()
                                _im.save(_buf, format="JPEG", quality=82)
                                frame_bytes = _buf.getvalue()

                        if not frame_bytes:
                            return None

                        from app.ai.factory import AIProviderFactory
                        vision_ai = AIProviderFactory.get_provider(preferred="openai", tier="fast")
                        vres = await vision_ai.generate_json(
                            prompt=(
                                'Inspect the main visible speaking presenter, influencer, or human model in this frame. '
                                'Reply strict JSON ONLY: {"visible_gender": "male" | "female" | "none"}. '
                                'Return "none" only when no clear human presenter/model is visible.'
                            ),
                            images=[frame_bytes],
                            temperature=0.0,
                            max_tokens=30,
                        )
                        vg = str((vres or {}).get("visible_gender") or "").strip().lower()
                        return vg if vg in ("male", "female") else None
                    except Exception as vg_err:
                        logger.debug(f"Visual gender probe skipped for {loc_asset}: {vg_err}")
                        return None

                ai_pairs = [(idx, url) for idx, url in generated_ai_clips.items() if url]
                if ai_pairs:
                    vg_vals = await asyncio.gather(*[_detect_visual_gender(u) for _, u in ai_pairs])
                    detected_by_scene = {idx: g for (idx, _), g in zip(ai_pairs, vg_vals) if g in ("male", "female")}

                    if detected_by_scene:
                        from app.ai.providers.voice_provider import resolve_speaker_voice_profile, OpenAITTSVoiceProvider, EdgeTTSVoiceProvider
                        use_openai_tts = isinstance(self.voice_provider, OpenAITTSVoiceProvider)
                        target_lang = script.language or request.language or "Hinglish"
                        base_speed = 1.04 if (request.voice_tone or request.tone or "").lower() == "energetic" else 1.0

                        # Propagate detected visual gender to matching speaker_id (e.g. char_1 in scene 1 & ending CTA)
                        speaker_target_gender: dict[str, str] = {}
                        for tr in scene_audio_tracks:
                            si = tr["scene_index"]
                            if si in detected_by_scene:
                                speaker_target_gender[tr["speaker_id"]] = detected_by_scene[si]

                        resync_tasks = []
                        resync_meta = []
                        resync_speaker_profiles: dict[str, dict] = {}
                        resync_gender_idx = {"male": 0, "female": 0}
                        for t_i, tr in enumerate(scene_audio_tracks):
                            si = tr["scene_index"]
                            sp_id = tr["speaker_id"]
                            vis_g = detected_by_scene.get(si) or speaker_target_gender.get(sp_id)
                            sc_obj = scenes_list[si] if si < len(scenes_list) else None
                            planned_g = (getattr(sc_obj, "speaker_gender", None) or "female").strip().lower() if sc_obj else "female"
                            if vis_g in ("male", "female") and vis_g != planned_g and sc_obj:
                                sp_role = tr.get("speaker_role") or "character"
                                v_style = getattr(sc_obj, "voice_style", None) or ("warm_storyteller" if sp_role == "narrator" else "excited_creator")
                                prof_key = f"{sp_id}:{vis_g}"
                                if prof_key not in resync_speaker_profiles:
                                    sp_idx = resync_gender_idx[vis_g]
                                    resync_gender_idx[vis_g] = sp_idx + 1
                                    resync_speaker_profiles[prof_key] = resolve_speaker_voice_profile(
                                        language=target_lang,
                                        speaker_id=sp_id,
                                        speaker_role=sp_role,
                                        speaker_gender=vis_g,
                                        voice_style=v_style,
                                        speaker_index=sp_idx,
                                    )
                                new_prof = resync_speaker_profiles[prof_key]
                                new_voice = new_prof["openai_voice"] if use_openai_tts else new_prof["edge_voice"]
                                raw_vo = (getattr(sc_obj, "voiceover", None) or "").strip()
                                raw_tts = (getattr(sc_obj, "tts_text", None) or "").strip()
                                sc_text = raw_tts or raw_vo
                                import re as _re
                                sc_text = _re.sub(r"(?:^|\s)[A-Z][a-zA-Z]{1,18}:\s*", " ", sc_text).strip()
                                if sc_text:
                                    sc_slot_dur = max(2.0, float(tr.get("scene_duration") or getattr(sc_obj, "duration_seconds", 5.0) or 5.0))
                                    async def _resynth_track(txt=sc_text, nv=new_voice, pr=new_prof, slot_d=sc_slot_dur):
                                        async def _call_vp(rate_v=pr.get("rate")):
                                            try:
                                                return await self.voice_provider.generate_audio(
                                                    text=txt,
                                                    language=target_lang,
                                                    voice=nv,
                                                    speed=base_speed,
                                                    rate_override=rate_v,
                                                    pitch_override=pr.get("pitch"),
                                                    style_instruction=pr.get("instruction"),
                                                )
                                            except TypeError:
                                                return await self.voice_provider.generate_audio(
                                                    text=txt,
                                                    language=target_lang,
                                                    voice=nv,
                                                    speed=base_speed,
                                                )
                                        u0 = await _call_vp()
                                        if u0 and isinstance(self.voice_provider, EdgeTTSVoiceProvider):
                                            lp = str(u0).lstrip("/\\")
                                            if os.path.exists(lp) and os.path.getsize(lp) > 200:
                                                d0 = float(self.quality_validator._probe_media(lp).get("duration") or 0.0)
                                                if d0 > (slot_d - 0.12):
                                                    fp = min(28, max(8, int(math.ceil(((d0 / max(1.0, slot_d - 0.22)) - 1.0) * 100))))
                                                    u1 = await _call_vp(f"+{fp}%")
                                                    if u1 and os.path.exists(str(u1).lstrip("/\\")):
                                                        d1 = float(self.quality_validator._probe_media(str(u1).lstrip("/\\")).get("duration") or 0.0)
                                                        if 0.2 < d1 < d0:
                                                            try:
                                                                os.remove(lp)
                                                            except Exception:
                                                                pass
                                                            return u1
                                        return u0
                                    resync_tasks.append(_resynth_track())
                                    resync_meta.append((t_i, si, sp_id, planned_g, vis_g, new_voice))

                        if resync_tasks:
                            new_urls = await asyncio.gather(*resync_tasks, return_exceptions=True)
                            for (t_i, si, sp_id, planned_g, vis_g, new_voice), new_u in zip(resync_meta, new_urls):
                                if isinstance(new_u, str) and new_u:
                                    old_u = scene_audio_tracks[t_i].get("audio_path")
                                    if old_u and old_u != new_u:
                                        try:
                                            old_loc = str(old_u).lstrip("/\\")
                                            if os.path.exists(old_loc):
                                                os.remove(old_loc)
                                        except Exception:
                                            pass
                                    act_d = scene_audio_tracks[t_i].get("scene_duration", 4.0)
                                    loc_new = str(new_u).lstrip("/\\")
                                    if os.path.exists(loc_new) and os.path.getsize(loc_new) > 200:
                                        pr_new = self.quality_validator._probe_media(loc_new)
                                        if pr_new.get("duration", 0.0) > 0.2:
                                            act_d = float(pr_new["duration"])
                                    scene_audio_tracks[t_i]["audio_path"] = new_u
                                    scene_audio_tracks[t_i]["voice"] = new_voice
                                    scene_audio_tracks[t_i]["actual_audio_duration"] = act_d
                                    if t_i == 0:
                                        audio_url = new_u
                                    voice_cast_used[sp_id] = new_voice
                                    visual_gender_sync.append({
                                        "scene_number": si + 1,
                                        "speaker_id": sp_id,
                                        "planned_gender": planned_g,
                                        "visual_gender": vis_g,
                                        "voice": new_voice,
                                    })
                            if visual_gender_sync:
                                logger.info(f"Reel job {job_id}: Visual-to-EdgeTTS gender auto-sync applied: {visual_gender_sync}")

            ai_clips_succeeded = [u for u in generated_ai_clips.values() if u]
            succeeded_ai_indices = [idx for idx, u in generated_ai_clips.items() if u]

            # ------------------------------------------------------------------
            # Stage D2: Dedicated Lip-Sync Engine for HUMAN_SPEAKING scenes
            # Never claim lip-sync succeeded unless a lip-sync provider actually synced the clip.
            # ------------------------------------------------------------------
            from app.ai.video_engine import LipSyncEngine
            lipsync_engine = LipSyncEngine()
            lipsync_indices = [
                idx for idx in succeeded_ai_indices
                if (
                    getattr(scenes_list[idx], "lipsync_required", False)
                    or getattr(scenes_list[idx], "speaking_category", "") == "HUMAN_SPEAKING"
                )
            ]
            lipsync_failures: list[dict[str, Any]] = []
            lipsync_succeeded_count = 0
            lipsync_active_provider = lipsync_engine.get_active_provider()
            lipsync_status = "not_required"

            if lipsync_indices and voiceover_mode != "none" and scene_audio_tracks:
                await _mark_step("Synchronizing Lip-Sync", "lipsync", 76, "Synchronizing Lip-Sync on speaking character scenes")
                track_by_scene = {tr["scene_index"]: tr for tr in scene_audio_tracks if tr.get("audio_path")}
                ls_jobs = []
                for s_idx in lipsync_indices:
                    tr = track_by_scene.get(s_idx)
                    vid_u = generated_ai_clips.get(s_idx)
                    if tr and vid_u:
                        ls_jobs.append((
                            s_idx,
                            lipsync_engine.sync_scene_clip(
                                video_path=vid_u,
                                audio_path=tr["audio_path"],
                                scene_duration=float(getattr(scenes_list[s_idx], "duration_seconds", 5) or 5),
                                actual_audio_duration=float(tr.get("actual_audio_duration") or 0.0),
                                speaker_id=tr.get("speaker_id") or "char_1",
                            ),
                        ))
                if ls_jobs:
                    ls_results = await asyncio.gather(*[c for _, c in ls_jobs], return_exceptions=True)
                    any_not_configured = False
                    for (s_idx, _), res in zip(ls_jobs, ls_results):
                        if isinstance(res, dict) and res.get("lip_synced") and _validate_ai_clip_file(res.get("video_url")):
                            old_clip = generated_ai_clips.get(s_idx)
                            generated_ai_clips[s_idx] = res["video_url"]
                            tr_match = track_by_scene.get(s_idx)
                            if tr_match is not None:
                                tr_match["lipsync_offset_sec"] = float(res.get("lipsync_offset_sec") or 0.0)
                            lipsync_succeeded_count += 1
                            if old_clip and old_clip != res["video_url"]:
                                try:
                                    loc_old = str(old_clip).lstrip("/\\")
                                    if "uploads/temp/" in loc_old.replace("\\", "/") and os.path.exists(loc_old):
                                        os.remove(loc_old)
                                except Exception:
                                    pass
                        else:
                            err_d = res if not isinstance(res, dict) else res.get("error")
                            st_d = "failed" if not isinstance(res, dict) else res.get("status")
                            if st_d == "provider_not_configured":
                                any_not_configured = True
                            lipsync_failures.append({"scene_number": s_idx + 1, "status": st_d, "error": str(err_d)})
                    if lipsync_succeeded_count == len(ls_jobs):
                        lipsync_status = "synchronized"
                    elif lipsync_succeeded_count > 0:
                        lipsync_status = "partial"
                    elif any_not_configured:
                        lipsync_status = "provider_not_configured"
                    else:
                        lipsync_status = "failed"

            ai_clips_succeeded = [u for u in generated_ai_clips.values() if u]
            veo_video_url = ai_clips_succeeded[0] if ai_clips_succeeded else None

            ai_video_seconds_planned = sum(int(getattr(scenes_list[i], "duration_seconds", 5) or 5) for i in ai_scene_indices)
            ai_video_seconds_generated = sum(int(getattr(scenes_list[i], "duration_seconds", 5) or 5) for i in succeeded_ai_indices)
            ffmpeg_seconds_planned = sum(
                int(getattr(sc, "duration_seconds", 3) or 3)
                for idx, sc in enumerate(scenes_list)
                if idx not in ai_scene_indices
            )

            influencer_ai_succeeded = any(
                (getattr(scenes_list[i], "scene_classification", "AI_VIDEO") == "AI_VIDEO")
                for i in succeeded_ai_indices
            )

            execution_validation = {
                "requires_ai_video": requires_ai_video,
                "is_influencer_ad": is_influencer_ad,
                "ai_scenes_planned": len(ai_scene_indices),
                "ai_scenes_succeeded": len(succeeded_ai_indices),
                "ai_scenes_failed": len(ai_scene_failures),
                "ai_video_seconds_planned": ai_video_seconds_planned,
                "ai_video_seconds_generated": ai_video_seconds_generated,
                "ffmpeg_seconds_planned": ffmpeg_seconds_planned,
                "influencer_ai_satisfied": (not is_influencer_ad) or influencer_ai_succeeded,
                "voice_cast": voice_cast_used,
                "scene_voice_tracks_count": len(scene_audio_tracks),
                "visual_gender_sync": visual_gender_sync,
                "lipsync_provider": lipsync_active_provider,
                "lipsync_status": lipsync_status,
                "lipsync_scenes_required": len(lipsync_indices),
                "lipsync_scenes_succeeded": lipsync_succeeded_count,
                "lipsync_failures": lipsync_failures,
                "failures": ai_scene_failures,
            }

            if video_provider_setting != "mock" and requires_ai_video:
                if not ai_clips_succeeded:
                    await self._update_job(job_id, {
                        "provider_status": "failed",
                        "provider_error": veo_fallback_reason or "AI video provider returned zero clips",
                        "ai_clips_used": 0,
                        "execution_validation": execution_validation,
                    })
                    raise Exception(
                        f"True Hybrid AI video generation aborted: zero AI video clips succeeded "
                        f"({veo_fallback_reason or 'provider failed'}). Refusing FFmpeg-only replacement."
                    )
                if is_influencer_ad and not influencer_ai_succeeded:
                    await self._update_job(job_id, {
                        "provider_status": "failed",
                        "provider_error": veo_fallback_reason or "Influencer AI_VIDEO clip failed",
                        "ai_clips_used": len(ai_clips_succeeded),
                        "execution_validation": execution_validation,
                    })
                    raise Exception(
                        f"Influencer advertisement requires actual AI-generated influencer video footage "
                        f"({veo_fallback_reason or 'influencer AI_VIDEO scene failed'})."
                    )

            if ai_clips_succeeded:
                await self._update_job(job_id, {
                    "provider_status": "completed" if not ai_scene_failures else "partial_success",
                    "ai_clips_used": len(ai_clips_succeeded),
                    "execution_validation": execution_validation,
                })
            elif video_provider_setting == "mock":
                await self._update_job(job_id, {
                    "provider": "mock_hybrid",
                    "provider_status": "mock",
                    "ai_clips_used": 0,
                    "execution_validation": execution_validation,
                })

            video_segments: list[str] = []
            temp_ai_clips_to_cleanup: list[str] = list(ai_clips_succeeded)
            for idx, sc in enumerate(scenes_list):
                if idx in ai_scene_indices:
                    seg_url = generated_ai_clips.get(idx)
                    if not seg_url and ai_clips_succeeded:
                        seg_url = ai_clips_succeeded[idx % len(ai_clips_succeeded)]
                    elif not seg_url:
                        raise Exception(f"AI video scene {idx + 1} produced no valid AI video clip.")
                else:
                    seg_url = generated_ai_clips.get(idx) or (
                        ai_clips_succeeded[idx % len(ai_clips_succeeded)] if ai_clips_succeeded else None
                    )
                    if not seg_url:
                        seg_url = non_ai_assets.get(idx)
                    if not seg_url:
                        seg_url = product_images[idx % len(product_images)] if product_images else None
                if not seg_url:
                    raise Exception(f"Scene {idx + 1} has no visual video asset.")
                if not primary_image and seg_url and not str(seg_url).lower().endswith(".mp4"):
                    primary_image = seg_url
                    original_image = original_image or seg_url
                video_segments.append(seg_url)

            if not video_segments:
                raise Exception("Could not generate visual assets for reel composition.")

            # -------------------------------------------------------------
            # Stage E: Compose Final 9:16 Video (Audio mixing, captions, BGM)
            # -------------------------------------------------------------
            await _mark_step("Composing Audio", "composing_audio", 83, "Composing Audio mix, voice ducking & loudness")
            await _mark_step("Applying FFmpeg Effects", "composing", 89, "Applying FFmpeg Effects, transitions & 1080x1920 render")
            
            b_colors = {
                "primary": brand.get("primary_color", "#7928CA"),
                "secondary": brand.get("secondary_color"),
                "accent": brand.get("accent_color")
            } if use_bk else None
            b_font = (brand.get("heading_font") or brand.get("font")) if use_bk else None
            b_logo = brand.get("logo_url") if use_bk else None

            final_video_url = await self.composer.compose_reel(
                video_segments=video_segments,
                audio_url=audio_url,
                brand_colors=b_colors,
                font_family=b_font,
                logo_url=b_logo,
                script=script,
                product_name=product_name,
                music_style=getattr(request, "music_style", "cinematic"),
                captions_enabled=bool(getattr(request, "captions_enabled", False)),
                voiceover_mode=voiceover_mode,
                aspect_ratio=getattr(request, "aspect_ratio", "9:16") or "9:16",
                scene_audio_tracks=scene_audio_tracks,
                brand_name=display_brand_name if use_bk else None,
                include_logo=bool(getattr(request, "include_logo", True)),
            )

            if not final_video_url:
                raise Exception("Failed to compose final video")

            # Clean up intermediate Runway raw clips in uploads/temp once final reel is composed
            for clip_ref in temp_ai_clips_to_cleanup:
                if clip_ref and "uploads/temp/" in str(clip_ref).replace("\\", "/"):
                    try:
                        tmp_clip = str(clip_ref).lstrip("/\\")
                        if os.path.exists(tmp_clip):
                            os.remove(tmp_clip)
                    except Exception:
                        pass

            # Ensure thumbnail_url exists even for pure text_to_video jobs without an input image
            if not primary_image:
                try:
                    import subprocess
                    import imageio_ffmpeg
                    local_vid = final_video_url.lstrip("/\\")
                    if os.path.exists(local_vid):
                        thumb_rel = f"/uploads/reels/{job_id}_thumb.jpg"
                        thumb_disk = thumb_rel.lstrip("/")
                        res_thumb = await asyncio.to_thread(
                            lambda: subprocess.run(
                                [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-ss", "0.5", "-i", local_vid, "-frames:v", "1", "-q:v", "3", thumb_disk],
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,
                            )
                        )
                        if res_thumb.returncode == 0 and os.path.exists(thumb_disk):
                            primary_image = thumb_rel
                except Exception as thumb_err:
                    logger.warning(f"Thumbnail extraction skipped for job {job_id}: {thumb_err}")

            # -------------------------------------------------------------
            # Stage F: Quality Validation & Completion
            # -------------------------------------------------------------
            await _mark_step("Final Quality Check", "validating_quality", 96, "Final Quality Check: probing FPS, duration & audio sync")
            validation_report = await self.quality_validator.validate_video(
                video_path=final_video_url,
                expected_duration=float(request.duration),
                fast_mode = True
            )
            logger.info(f"Reel job {job_id} quality report: {validation_report}")

            if "Completed" not in completed_steps:
                completed_steps.append("Completed")

            await self._update_job(job_id, {
                "status": "completed",
                "progress": 100,
                "stage": "Completed",
                "pipeline_step": "Completed",
                "completed_steps": list(completed_steps),
                "video_url": final_video_url,   
                "thumbnail_url": primary_image,      
                "audio_url": audio_url,
                "original_image_url": original_image,
                "enhanced_image_url": enhanced_image,
                "product_name": product_name,
                "product_category": product_category,
                "product_description": product_desc,
                "quality_report": validation_report,
                "motion_classification": validation_report.get("classification"),
                "motion_score": validation_report.get("motion_score"),
                "diversity_score": validation_report.get("diversity_score"),
                "use_brand_kit": use_bk,
                "brand_kit_applied": use_bk,
                "brand": brand if use_bk else None,
            })
            logger.info(f"Reel job {job_id} successfully completed for product: {product_name} (motion: {validation_report.get('classification')}, use_brand_kit={use_bk})")

            from app.services.notification_helper import notify_user
            await notify_user(
                user_id=user_id,
                notif_type="ai_reel",
                title="Your Reel is Ready!",
                message=f"Reel '{product_name}' has finished generating and is ready to download or publish.",
                action_url="/create/reel",
                dedupe_key=f"reel_done_{job_id}",
                db=self.db,
            )
            
        except Exception as e:
            err_msg = str(e).strip() or repr(e)
            if len(err_msg) > 250:
                err_msg = err_msg[:250] + "..."
                
            logger.error(f"Reel generation failed for job {job_id}: {traceback.format_exc()}")
            await self._update_job(job_id, {
                "status": "failed",
                "progress": 0,
                "stage": f"Failed: {err_msg}"
            })

            from app.services.notification_helper import notify_user
            await notify_user(
                user_id=user_id,
                notif_type="ai_reel_failed",
                title="Reel Generation Failed",
                message=f"Your reel generation could not be completed ({err_msg}). Credits have been refunded.",
                action_url="/create/reel",
                dedupe_key=f"reel_fail_{job_id}",
                db=self.db,
            )
            
            # Safe credit refund on failed jobs
            try:
                from app.services.credit_service import CreditService
                await CreditService.refund_credits(self.db, user_id=user_id, action="ai_reel", job_id=job_id)
            except Exception as refund_err:
                logger.error(f"Failed to refund credits for job {job_id}: {refund_err}")