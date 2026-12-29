from app.ai.providers.openai_provider import OpenAIServiceError
import os



import uuid



import logging



import urllib.parse



import httpx



import base64



import io



import re



from typing import Optional, Dict, Any, List



from PIL import Image



from app.core.config import settings







logger = logging.getLogger(__name__)







# Curated, photorealistic, commercial-grade authentic Indian & global images by category



CURATED_CATEGORY_IMAGES = {



    "holi": [



        "/uploads/indian_assets/holi_2.jpg",



        "/uploads/indian_assets/holi_1.jpg",



    ],



    "diwali": [



        "/uploads/indian_assets/diwali_1.jpg",



    ],



    "festive": [



        "/uploads/indian_assets/holi_2.jpg",



        "/uploads/indian_assets/diwali_1.jpg",



        "/uploads/indian_assets/holi_1.jpg",



    ],



    "lehenga": [



        "/uploads/indian_assets/lehenga_1.jpg",



        "https://images.unsplash.com/photo-1583391733956-3750e0ff4e8b?w=1080&q=85",



    ],



    "saree": [



        "/uploads/indian_assets/saree_1.jpg",



        "https://images.unsplash.com/photo-1610030469983-98e550d6193c?w=1080&q=85",



    ],



    "jewelry": [



        "/uploads/indian_assets/jewelry_1.jpg",



    ],



    "streetwear": [



        "/uploads/indian_assets/streetwear_1.jpg",



    ],



    "laptop": [



        "https://images.unsplash.com/photo-1517336714731-489689fd1ca8?w=1080&q=85",



        "https://images.unsplash.com/photo-1496181133206-80ce9b88a853?w=1080&q=85",



    ],



    "tech": [



        "https://images.unsplash.com/photo-1590658268037-6bf12165a8df?w=1080&q=85",



        "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?w=1080&q=85",



    ],



    "beauty": [



        "https://images.unsplash.com/photo-1620916566398-39f1143ab7be?w=1080&q=85",



        "https://images.unsplash.com/photo-1556228720-195a672e8a03?w=1080&q=85",



    ],



    "food": [



        "https://images.unsplash.com/photo-1546069901-ba9599a7e63c?w=1080&q=85",



        "https://images.unsplash.com/photo-1559056199-641a0ac8b55e?w=1080&q=85",



    ],



    "general": [



        "https://images.unsplash.com/photo-1523275335684-37898b6baf30?w=1080&q=85",



    ]



}











class ImageGenerator:



    def __init__(self, api_url: str = None, api_key: str = None):



        self.api_url = api_url or getattr(settings, "IMAGE_API_URL", "https://api.openai.com/v1/images/generations")



        self.api_key = api_key or getattr(settings, "OPENAI_API_KEY", None)



        self.temp_dir = "uploads/temp"



        os.makedirs(self.temp_dir, exist_ok=True)







    def _detect_category(self, text: str) -> str:



        t = (text or "").lower()



        if any(k in t for k in ["holi", "gulal", "rang", "pichkari"]):



            return "holi"



        if any(k in t for k in ["diwali", "diya", "deepavali", "crackers"]):



            return "diwali"



        if any(k in t for k in ["festiv", "celebrat", "puja", "pooja", "navratri", "eid"]):



            return "festive"



        if any(k in t for k in ["lehenga", "choli", "anarkali", "sherwani", "bridal wear", "ethnic wear", "wedding"]):



            return "lehenga"



        if any(k in t for k in ["saree", "sari", "banarasi", "silk saree", "kanjivaram", "chanderi", "paithani"]):



            return "saree"



        if any(k in t for k in ["jewelry", "jewellery", "necklace", "earring", "ring", "bangle", "diamond", "polki", "gold"]):



            return "jewelry"



        if any(k in t for k in ["laptop", "macbook", "notebook", "computer", "pc", "desktop", "monitor", "keyboard"]):



            return "laptop"



        if any(k in t for k in ["earbuds", "headphone", "smartwatch", "watch", "tablet", "gadget", "tech", "electronics"]):



            return "tech"



        if any(k in t for k in ["serum", "beauty", "skin", "makeup", "glow", "skincare", "cream", "lotion", "cosmetic", "lipstick"]):



            return "beauty"



        if any(k in t for k in ["food", "coffee", "tea", "biryani", "snack", "drink", "beverage", "sweet", "burger", "pizza", "dining"]):



            return "food"



        if any(k in t for k in ["hoodie", "streetwear", "jacket", "tshirt", "t-shirt", "sneaker", "shoes", "jeans", "pants", "clothing", "apparel"]):



            return "streetwear"



        return "general"







    def _crop_watermark_and_save(self, raw_bytes: bytes, target_path: str, target_size: tuple = (1080, 1080)) -> bool:



        """Removes bottom watermark bar and resizes back to target resolution with high quality filter."""



        try:



            img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")



            w, h = img.size



            # The watermark is contained within the bottom 48 pixels



            clean_h = max(100, h - 48)



            cropped = img.crop((0, 0, w, clean_h))



            final_img = cropped.resize(target_size, Image.Resampling.LANCZOS)



            final_img.save(target_path, format="JPEG", quality=95)



            return True



        except Exception as e:



            logger.warning(f"Could not crop watermark: {e}")



            try:



                with open(target_path, "wb") as f:



                    f.write(raw_bytes)



                return True



            except Exception:



                return False







    async def _try_openai_image_generation(
        self,
        prompt: str,
        pil_refs: Optional[List[Image.Image]],
        local_path: str,
        aspect_ratio: str = "1:1",
        quality: str = "low",
    ) -> Optional[str]:
        """Attempts direct OpenAI image generation using the configured GPT image model."""
        if not getattr(settings, "OPENAI_API_KEY", None):
            return None

        try:
            import base64
            from app.ai.providers.openai_provider import OpenAIProvider

            provider = OpenAIProvider()
            model_name = getattr(settings, "OPENAI_IMAGE_MODEL", "gpt-image-2") or "gpt-image-2"
            resolved_quality = quality if quality in ("low", "medium", "high", "auto") else "low"
            ar = (aspect_ratio or "1:1").strip()
            size_map = {
                "1:1": "1024x1024",
                "16:9": "1536x1024",
                "9:16": "1024x1536",
                "4:5": "1024x1536",
            }
            openai_size = size_map.get(ar, "1024x1024")
            logger.info(f"Attempting OpenAI image generation with {model_name} (size={openai_size}, ar={ar}, quality={resolved_quality})...")

            if pil_refs and len(pil_refs) > 0:
                try:
                    import io as _io
                    ref_payloads = []
                    for idx, raw_ref in enumerate(pil_refs[:5]):
                        ref_img = raw_ref.copy()
                        ref_img.thumbnail((768, 768), Image.Resampling.BILINEAR)
                        buf = _io.BytesIO()
                        ref_img.save(buf, format="PNG")
                        ref_payloads.append((f"ref_{idx}.png", buf.getvalue(), "image/png"))

                    multi_note = (
                        f"You are given {len(ref_payloads)} pinned reference product/brand images. "
                        "Include and feature ALL of these pinned items cohesively together in a single clean, natural commercial composition, "
                        if len(ref_payloads) > 1
                        else ""
                    )
                    edit_prompt = (
                        f"{multi_note}Strictly preserve the exact physical products, logos, objects, shapes, labels, colors, and visual identities shown in the attached reference images without replacing them. "
                        f"Faithfully execute EVERY scene detail, prop, background, text/offer, color, person, and styling requested here while enhancing lighting and commercial polish: {prompt}"
                    )
                    logger.info(
                        f"Attempting OpenAI image edit with {len(ref_payloads)} pinned reference image(s) "
                        f"({model_name}, size={openai_size}, ar={ar}, quality={resolved_quality})..."
                    )
                    try:
                        res = await provider.edit_image(
                            image=ref_payloads,
                            prompt=edit_prompt,
                            size=openai_size,
                            model=model_name,
                            quality=resolved_quality,
                        )
                    except Exception as multi_err:
                        if len(ref_payloads) > 1:
                            logger.warning(f"Multi-image edit failed ({multi_err}), retrying with primary reference image.")
                            res = await provider.edit_image(
                                image=ref_payloads[0],
                                prompt=edit_prompt,
                                size=openai_size,
                                model=model_name,
                                quality=resolved_quality,
                            )
                        else:
                            raise multi_err
                except Exception as edit_err:
                    logger.warning(f"OpenAI image edit with reference failed ({edit_err}), falling back to generate_image.")
                    res = await provider.generate_image(
                        prompt=prompt,
                        size=openai_size,
                        model=model_name,
                        quality=resolved_quality,
                    )
            else:
                res = await provider.generate_image(
                    prompt=prompt,
                    size=openai_size,
                    model=model_name,
                    quality=resolved_quality,
                )

            # Check for base64 image
            b64_data = res.get("b64_json")
            if not b64_data and res.get("images") and isinstance(res["images"], list) and len(res["images"]) > 0:
                b64_data = res["images"][0].get("b64_json")

            if b64_data:
                b64_bytes = base64.b64decode(b64_data)
                if len(b64_bytes) > 500:
                    with open(local_path, "wb") as f:
                        f.write(b64_bytes)
                    if ar == "4:5":
                        try:
                            with Image.open(local_path) as im:
                                w, h = im.size
                                target_h = min(h, int(round(w * 5 / 4)))
                                top = max(0, (h - target_h) // 2)
                                im.crop((0, top, w, top + target_h)).convert("RGB").save(local_path, "JPEG", quality=92)
                        except Exception as crop_err:
                            logger.warning(f"4:5 crop notice: {crop_err}")
                    logger.info(f"Successfully saved OpenAI base64 image ({len(b64_bytes)} bytes) to {local_path}")
                    if "uploads" in local_path.replace("\\", "/"):
                        try:
                            from app.services.media_store import save_file_to_db
                            await save_file_to_db(local_path, content_type="image/jpeg")
                        except Exception:
                            pass
                    return local_path







            # Check for URL image



            img_url = res.get("url") or res.get("image_url")



            if not img_url and res.get("images") and isinstance(res["images"], list) and len(res["images"]) > 0:



                img_url = res["images"][0].get("url")







            if img_url:



                async with httpx.AsyncClient(timeout=30.0) as client:



                    r = await client.get(img_url)



                    if r.status_code == 200 and len(r.content) > 1000:



                        with open(local_path, "wb") as f:



                            f.write(r.content)



                        logger.info("Successfully generated and saved OpenAI image")



                        return local_path



        except Exception as e:
            logger.warning(f"OpenAI image generation error (falling back to visual engine): {e}")
            return None
        return None







    async def generate(
        self,
        prompt: str,
        product_image: str | None = None,
        seed: int = 42,
        scene_idx: int = 0,
        aspect_ratio: str = "1:1",
        pil_refs: Optional[List[Image.Image]] = None,
        quality: str = "low",
        pre_engineered: bool = False,
    ) -> Dict[str, Any]:



        # 1. If explicit product image URL provided, prioritize it



        if product_image and isinstance(product_image, str) and (product_image.startswith("http") or os.path.exists(product_image)):



            return {"image_url": product_image}







        clean_prompt = prompt.replace('\n', ' ').strip()



        category = self._detect_category(clean_prompt)



        curated_list = CURATED_CATEGORY_IMAGES.get(category, CURATED_CATEGORY_IMAGES["general"])



        



        # Pick curated index based on seed + scene_idx for diverse regeneration



        chosen_curated = curated_list[(abs(seed) + scene_idx) % len(curated_list)]







        ar = (aspect_ratio or "9:16").strip()
        if ar == "1:1":
            width, height = 1080, 1080
            orientation_str = "square 1:1 aspect ratio, centered balanced composition"
        elif ar == "4:5":
            width, height = 1080, 1350
            orientation_str = "4:5 vertical Instagram portrait framing"
        elif ar == "16:9":
            width, height = 1280, 720
            orientation_str = "16:9 widescreen landscape composition"
        else:
            ar = "9:16"
            width, height = 720, 1280
            orientation_str = "9:16 vertical full-frame composition"







        local_filename = f"gen_{uuid.uuid4().hex[:12]}.jpg"



        local_path = os.path.join(self.temp_dir, local_filename)







        # Only route to standalone logo generator when the user explicitly wants a standalone logo/icon (not a post/scene featuring a product)
        low_clean_p = clean_prompt.lower()
        logo_triggers = ["logo", "emblem", "monogram", "brand mark", "vector icon", "brand crest", "minimalist icon"]
        post_scene_terms = ["post", "banner", "poster", "flyer", "advertisement", "ad ", "product", "smartphone", "phone", "bottle", "aircraft", "jet", "car", "shirt", "shoes", "watch", "laptop", "terminal", "background", "lighting", "scene"]
        is_logo_scene = any(w in low_clean_p for w in logo_triggers) and not any(s in low_clean_p for s in post_scene_terms)

        if is_logo_scene:
            return await self.generate_logo(prompt=clean_prompt, seed=seed, width=width, height=height, target_path=local_path)







        if pre_engineered:
            final_prompt = clean_prompt[:3000].strip()
        else:
            # 2. Build strictly photorealistic prompt with authentic Indian ethnicity for human/scene images
            filtered_prompt = clean_prompt
            non_photo_styles = ["cartoon", "anime", "illustration", "drawing", "sketch", "painting", "vector", "3d render", "cgi", "flat design", "minimalist graphic", "poster"]
            requests_stylized = any(s in clean_prompt.lower() for s in non_photo_styles)

            human_terms = [
                "woman", "women", "girl", "girls", "man", "men", "boy", "boys", "people", "person",
                "model", "face", "portrait", "bride", "groom", "couple", "holi", "diwali", "festiv",
                "celebrat", "saree", "lehenga", "kurta", "sherwani", "ethnic", "fashion"
            ]
            is_human_scene = any(k in filtered_prompt.lower() for k in human_terms)

            if is_human_scene and not requests_stylized and "indian" not in clean_prompt.lower():
                indian_ethnicity_clause = ", natural South Asian / Indian features and warm skin tone"
            else:
                indian_ethnicity_clause = ""

            if requests_stylized:
                realistic_photo_prompt = (
                    f"{filtered_prompt.strip()}{indian_ethnicity_clause}, "
                    f"{orientation_str}, crisp clean artwork, high detail, no watermark"
                )
            else:
                realistic_photo_prompt = (
                    f"{filtered_prompt.strip()}{indian_ethnicity_clause}, "
                    f"high-resolution commercial studio quality, balanced natural lighting, crisp textures, "
                    f"{orientation_str}, no watermark"
                )

            final_prompt = realistic_photo_prompt[:3000].strip()

        # 3. Attempt OpenAI Direct Generation (gpt-image-2)
        try:
            openai_result_path = await self._try_openai_image_generation(
                prompt=final_prompt,
                pil_refs=pil_refs,
                local_path=local_path,
                aspect_ratio=ar,
                quality=quality,
            )
            if openai_result_path and os.path.exists(openai_result_path):
                public_url = settings.get_public_url(f"/uploads/temp/{local_filename}")
                return {"image_url": public_url, "local_path": local_path, "provider": "openai"}
        except Exception as e_openai:
            logger.warning(f"OpenAI image generation not available, falling back: {e_openai}")

        # 4. Fallback to Runway Image API when configured
        if getattr(settings, "RUNWAYML_API_SECRET", None):
            try:
                from app.ai.providers.runway_provider import RunwayVideoProvider
                rw = RunwayVideoProvider()
                rw_img = await rw.generate_image(
                    prompt=final_prompt,
                    aspect_ratio=ar,
                    out_dir=self.temp_dir,
                    image_model="gen4_image_turbo",
                )
                rw_url = rw_img.get("image_url")
                if rw_url:
                    public_url = settings.get_public_url(rw_url)
                    return {"image_url": public_url, "local_path": rw_url.lstrip("/"), "provider": "runway"}
            except Exception as e_rw:
                logger.warning(f"Runway image generation fallback notice: {e_rw}")

        # 5. Secondary Fallback to Pollinations AI Image Engine (ultra-fast, photorealistic, no API key required)
        safe_prompt = urllib.parse.quote(final_prompt[:400])
        candidate_urls = [
            f"https://image.pollinations.ai/prompt/{safe_prompt}?width={width}&height={height}&seed={seed}&nologo=true&safe=true",
            f"https://image.pollinations.ai/prompt/{safe_prompt}?width=1080&height=1080&seed={seed}&nologo=true&safe=true",
            f"https://image.pollinations.ai/prompt/{safe_prompt}?seed={seed}&nologo=true&safe=true",
        ]

        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        async with httpx.AsyncClient(timeout=30.0, headers=headers) as client:
            for render_url in candidate_urls:
                try:
                    res = await client.get(render_url, follow_redirects=True)
                    if res.status_code == 200 and len(res.content) > 3000:
                        cleaned_ok = self._crop_watermark_and_save(res.content, local_path, (width, height))
                        if not cleaned_ok or not os.path.exists(local_path):
                            with open(local_path, "wb") as f:
                                f.write(res.content)
                        if os.path.exists(local_path) and os.path.getsize(local_path) > 1000:
                            public_url = settings.get_public_url(f"/uploads/temp/{local_filename}")
                            return {"image_url": public_url, "local_path": local_path, "provider": "ai_engine"}
                except Exception as ex_p:
                    logger.warning(f"Pollinations generation attempt notice: {ex_p}")

        # 5. Guaranteed curated / authentic image fallback
        if chosen_curated:
            if chosen_curated.startswith("http"):
                return {"image_url": chosen_curated, "provider": "curated"}
            public_url = settings.get_public_url(chosen_curated)
            return {"image_url": public_url, "provider": "curated"}

        fallback_url = f"https://images.unsplash.com/photo-1523275335684-37898b6baf30?w={width}&q=85"
        return {"image_url": fallback_url, "provider": "fallback"}



    async def generate_logo(



        self,



        prompt: str,



        seed: int = 42,



        width: int = 1024,



        height: int = 1024,



        target_path: Optional[str] = None



    ) -> Dict[str, Any]:



        """



        Dedicated, high-quality AI logo generation engine.



        Bypasses photographic human camera clauses and category photo intercepts.



        Produces clean vector, 3D emblem, and brand logo artwork.



        """



        clean_prompt = prompt.replace('\n', ' ').strip()



        local_filename = f"logo_{uuid.uuid4().hex[:12]}.png"



        local_path = target_path or os.path.join(self.temp_dir, local_filename)



        os.makedirs(os.path.dirname(local_path), exist_ok=True)







        # 1. Attempt OpenAI direct generation if configured



        openai_result_path = await self._try_openai_image_generation(



            prompt=clean_prompt,



            pil_refs=None,



            local_path=local_path



        )



        if openai_result_path and os.path.exists(openai_result_path):
            rel_path = "/" + local_path.replace("\\", "/").lstrip("/")
            public_url = settings.get_public_url(rel_path)
            return {"image_url": public_url, "local_path": local_path, "provider": "openai"}







        # 2. Pollinations vector logo pipeline



        safe_prompt = urllib.parse.quote(clean_prompt)



        candidate_urls = [



            f"https://image.pollinations.ai/prompt/{safe_prompt}?width={width}&height={height}&seed={seed}",



            f"https://image.pollinations.ai/prompt/{safe_prompt}?width=768&height=768&seed={seed}",



            f"https://image.pollinations.ai/prompt/{safe_prompt}?seed={seed}",



        ]







        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}



        async with httpx.AsyncClient(timeout=30.0, headers=headers) as client:



            for render_url in candidate_urls:



                try:



                    res = await client.get(render_url, follow_redirects=True)



                    if res.status_code == 200 and len(res.content) > 3000:



                        # Crop any bottom watermark bar and save crisp PNG



                        cleaned_ok = self._crop_watermark_and_save(res.content, local_path, (width, height))



                        if not cleaned_ok or not os.path.exists(local_path):



                            img = Image.open(io.BytesIO(res.content))



                            img.save(local_path, format="PNG", optimize=True)







                        if os.path.exists(local_path):
                            rel_url = settings.get_public_url("/" + local_path.replace("\\", "/").lstrip("/"))
                            logger.info(f"Generated AI Logo saved to: {local_path}")



                            return {



                                "image_url": rel_url,



                                "local_path": local_path,



                                "provider": "ai-logo-engine"



                            }



                except Exception as e:



                    logger.warning(f"Logo candidate failed for {render_url}: {e}")



                    continue







        # 3. High-Quality Vector Emblem Synthesis Fallback



        try:



            from app.ai.image.logo_designer import generate_artistic_brand_logo



            b_name = "Brand"



            if "'" in clean_prompt:



                b_name = clean_prompt.split("'")[1]



            elif "for " in clean_prompt.lower():



                b_name = clean_prompt.lower().split("for ")[1].split(",")[0].strip().title()







            art_path = generate_artistic_brand_logo(



                business_name=b_name,



                target_path=local_path,



                seed=seed



            )



            rel_url = f"/uploads/brand/{os.path.basename(art_path)}"



            logger.info(f"Generated artistic brand logo fallback saved: {rel_url}")



            return {



                "image_url": rel_url,



                "local_path": art_path,



                "provider": "artistic-logo-designer"



            }



        except Exception as fallback_err:



            logger.error(f"Artistic fallback failed: {fallback_err}")



            raise Exception("AI Logo generation engine timed out or was temporarily unavailable. Please try again.")











