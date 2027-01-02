"""
AI Avatar & Virtual Try-On Service.
Provides:
  1. Garment-only Vision validation (blocks non-clothing items at 0 credit cost).
  2. Person framing detection (face_only / upper_body / full_body) + auto canvas expansion for face-only selfies.
  3. High-fidelity Virtual Try-On via multi-image OpenAI edit_image (input_fidelity="high").
  4. High-fidelity Face-Locked AI Avatar generation from prompt + user selfie.
  5. Direct save to Content Library (`contents` collection) with public HTTPS URLs.
"""

import base64
import io
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
from fastapi import HTTPException
from PIL import Image, ImageOps

from app.ai.providers.openai_provider import OpenAIProvider
from app.core.config import settings
from app.services.credit_service import CreditService
from app.services.media_store import save_file_to_db
from app.services.subscription_service import SubscriptionService

logger = logging.getLogger(__name__)

GENERATED_DIR = Path("uploads/photoshoot/generated")


def _ensure_dir() -> None:
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)


def _to_png_bytes(raw_bytes: bytes, max_dim: int = 1280) -> bytes:
    """Normalizes EXIF orientation, converts to RGB, resizes safely, and returns PNG bytes."""
    img = Image.open(io.BytesIO(raw_bytes))
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _expand_face_only_canvas(person_png_bytes: bytes) -> bytes:
    """
    Expands a close-up face-only selfie into a portrait canvas by placing the
    original face photo in the upper-center so the AI can naturally outpaint
    shoulders, torso, and the target shirt without shrinking or altering the face.
    """
    face_img = Image.open(io.BytesIO(person_png_bytes)).convert("RGB")
    canvas_w, canvas_h = 1024, 1360
    face_box_w = 560
    face_img.thumbnail((face_box_w, 560), Image.Resampling.LANCZOS)

    # Sample soft ambient background color from top corners of the selfie
    w, h = face_img.size
    corners = [
        face_img.getpixel((0, 0)),
        face_img.getpixel((max(0, w - 1), 0)),
    ]
    bg_color = tuple(int((corners[0][c] + corners[1][c]) / 2) for c in range(3))

    canvas = Image.new("RGB", (canvas_w, canvas_h), bg_color)
    paste_x = (canvas_w - w) // 2
    paste_y = 70
    canvas.paste(face_img, (paste_x, paste_y))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


async def _extract_image_bytes_from_result(res: Dict[str, Any]) -> bytes:
    """Extracts raw image bytes from OpenAIProvider.edit_image response."""
    b64_data = res.get("b64_json")
    if not b64_data and isinstance(res.get("images"), list) and res["images"]:
        b64_data = res["images"][0].get("b64_json")
    if b64_data:
        return base64.b64decode(b64_data)

    img_url = res.get("url") or res.get("image_url")
    if not img_url and isinstance(res.get("images"), list) and res["images"]:
        img_url = res["images"][0].get("url")
    if img_url:
        async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
            resp = await client.get(img_url)
            if resp.status_code == 200 and len(resp.content) > 500:
                return resp.content

    raise ValueError("AI image provider returned an empty image response.")


async def _save_generated_jpeg(raw_img_bytes: bytes, prefix: str) -> tuple[str, str]:
    """Saves generated image bytes as optimized JPEG and returns (filename, rel_url)."""
    _ensure_dir()
    img = Image.open(io.BytesIO(raw_img_bytes)).convert("RGB")
    filename = f"{prefix}_{uuid.uuid4().hex[:12]}.jpg"
    file_path = GENERATED_DIR / filename
    img.save(file_path, format="JPEG", quality=92, optimize=True)
    try:
        await save_file_to_db(str(file_path), content_type="image/jpeg")
    except Exception:
        pass
    return filename, f"/uploads/photoshoot/generated/{filename}"


class TryOnAvatarService:
    @staticmethod
    async def validate_garment_image(garment_bytes: bytes) -> Dict[str, Any]:
        """
        Inspects uploaded product image using Vision AI.
        Allows ONLY clothing/apparel (flat-lay, hanger, or worn by mannequin/model).
        Rejects bottles, phones, shoes, bags, electronics, cosmetics, food, etc.
        """
        provider = OpenAIProvider()
        png_bytes = _to_png_bytes(garment_bytes, max_dim=1024)
        prompt = (
            "Inspect this image strictly for a Virtual Clothing Try-On app. "
            "Determine if the main subject is wearable CLOTHING / APPAREL "
            "(such as shirt, t-shirt, polo, kurta, saree, lehenga, suit, blazer, jacket, hoodie, sweater, dress, gown, top, blouse, jeans, trousers, skirt — "
            "whether flat-lay, on a hanger, or worn on a mannequin/model). "
            "Return FALSE for is_clothing if it is a bottle, phone, watch, electronics, shoes, footwear, handbag, cosmetics, food, furniture, or non-clothing object. "
            "Respond strictly as JSON with keys: "
            '{"is_clothing": true/false, "garment_category": "top_wear|full_outfit|bottom_wear|non_clothing", '
            '"garment_type": "short name e.g. Cotton Casual Shirt", '
            '"garment_summary": "exact color, collar/neckline, sleeve length, pattern, print/logo, and fabric texture"}'
        )
        res = await provider.generate_json(prompt=prompt, images=[png_bytes], temperature=0.1)
        is_clothing = bool(res.get("is_clothing"))
        category = str(res.get("garment_category") or "non_clothing").strip().lower()
        if not is_clothing or category == "non_clothing":
            raise HTTPException(
                status_code=400,
                detail="You can only upload clothing/apparel items. Other products cannot be uploaded."
            )
        return {
            "success": True,
            "is_clothing": True,
            "garment_category": category,
            "garment_type": res.get("garment_type") or "Clothing",
            "garment_summary": res.get("garment_summary") or "Apparel item",
        }

    @staticmethod
    async def inspect_person_image(person_bytes: bytes) -> Dict[str, Any]:
        """Detects person presence, framing (face_only / upper_body / full_body), and identity traits."""
        provider = OpenAIProvider()
        png_bytes = _to_png_bytes(person_bytes, max_dim=1024)
        prompt = (
            "Inspect this user photo for an AI Avatar / Virtual Try-On studio. "
            "Respond strictly as JSON with keys: "
            '{"has_person": true/false, "framing": "face_only|upper_body|full_body", '
            '"person_summary": "concise description of gender, approximate age, skin tone, hair style/color, facial hair/glasses, and facial expression"}'
        )
        res = await provider.generate_json(prompt=prompt, images=[png_bytes], temperature=0.1)
        if not res.get("has_person"):
            raise HTTPException(
                status_code=400,
                detail="Please upload a clear photo of a person/face (no person detected)."
            )
        framing = str(res.get("framing") or "upper_body").strip().lower()
        if framing not in ("face_only", "upper_body", "full_body"):
            framing = "upper_body"
        return {
            "has_person": True,
            "framing": framing,
            "person_summary": res.get("person_summary") or "person",
        }

    @staticmethod
    async def generate_virtual_tryon(
        db,
        user_id: str,
        person_bytes: bytes,
        garment_bytes: bytes,
        custom_prompt: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Generates a photorealistic Virtual Try-On image preserving the user's exact face
        and dressing them in the exact uploaded garment.
        """
        person_png = _to_png_bytes(person_bytes, max_dim=1280)
        garment_png = _to_png_bytes(garment_bytes, max_dim=1280)

        # 1. Free validation before touching credits
        garment_info = await TryOnAvatarService.validate_garment_image(garment_png)
        person_info = await TryOnAvatarService.inspect_person_image(person_png)

        framing = person_info["framing"]
        garment_cat = garment_info["garment_category"]

        if garment_cat == "bottom_wear" and framing == "face_only":
            raise HTTPException(
                status_code=400,
                detail="To try on bottom-wear (jeans/trousers/skirt), please upload a half-body or full-body photo."
            )

        # 2. Check plan & credits
        await SubscriptionService.check_feature_access(db, str(user_id), "ai_photoshop")
        await CreditService.check_credits(db, str(user_id), "ai_photoshop")

        job_id = f"tryon_{uuid.uuid4().hex[:12]}"
        await CreditService.deduct_credits(db, str(user_id), "ai_photoshop")

        try:
            prepared_person = _expand_face_only_canvas(person_png) if framing == "face_only" else person_png
            framing_instruction = (
                "The first image is a close-up face placed at the top of a studio canvas. "
                "Keep the person's EXACT face, eyes, nose, lips, skin tone, hair, beard, and expression 100% identical and untouched, "
                "and naturally extend/outpaint their neck, shoulders, arms, and upper torso wearing the garment from the second image."
                if framing == "face_only"
                else "Keep the person's EXACT face, identity, skin tone, hair, expression, body proportions, and pose from the first image 100% unchanged. "
                "Replace ONLY their outfit with the exact garment shown in the second image."
            )

            extra = f" Additional styling instruction: {custom_prompt.strip()}." if (custom_prompt and custom_prompt.strip()) else ""
            prompt = (
                f"Photorealistic commercial Virtual Try-On photograph. "
                f"{framing_instruction} "
                f"Person traits to preserve: {person_info['person_summary']}. "
                f"Garment to wear from the second reference image: {garment_info['garment_type']} — {garment_info['garment_summary']}. "
                f"Preserve the garment's exact color, fabric texture, collar, buttons, patterns, and prints with natural realistic fabric folds and studio lighting. "
                f"Do NOT alter or beautify the person's face. Result must look like a real unedited camera photograph.{extra}"
            )

            provider = OpenAIProvider()
            preferred_model = getattr(settings, "OPENAI_IMAGE_MODEL", "gpt-image-1") or "gpt-image-1"
            try:
                res = await provider.edit_image(
                    image=[prepared_person, garment_png],
                    prompt=prompt,
                    size="1024x1536" if framing in ("face_only", "full_body") else "1024x1024",
                    model=preferred_model,
                    input_fidelity="high",
                    quality="high",
                )
            except Exception as size_err:
                logger.warning(f"Try-on edit fallback to 1024x1024: {size_err}")
                res = await provider.edit_image(
                    image=[prepared_person, garment_png],
                    prompt=prompt,
                    size="1024x1024",
                    input_fidelity="high",
                )

            raw_bytes = await _extract_image_bytes_from_result(res)
            filename, rel_url = await _save_generated_jpeg(raw_bytes, "tryon")
            _, person_rel_url = await _save_generated_jpeg(person_png, "tryon_person")
            _, garment_rel_url = await _save_generated_jpeg(garment_png, "tryon_garment")
            public_url = settings.get_public_url(rel_url)

            image_id = f"tryon_{uuid.uuid4().hex[:12]}"
            now = datetime.now(timezone.utc)
            await db["photoshoot_images"].insert_one({
                "image_id": image_id,
                "user_id": str(user_id),
                "session_id": job_id,
                "image_type": "virtual_tryon",
                "style_applied": garment_info["garment_type"],
                "prompt": (custom_prompt or garment_info.get("garment_summary") or "").strip(),
                "aspect_ratio": "3:4" if framing in ("face_only", "full_body") else "1:1",
                "filename": filename,
                "url": rel_url,
                "public_url": public_url,
                "person_image_url": person_rel_url,
                "garment_image_url": garment_rel_url,
                "is_saved": False,
                "created_at": now,
            })

            try:
                from app.api.endpoints.admin_suite import _clear_admin_cache
                _clear_admin_cache("photoshoot_full")
            except Exception:
                pass

            return {
                "success": True,
                "image_id": image_id,
                "url": public_url,
                "person_framing": framing,
                "garment_type": garment_info["garment_type"],
                "garment_summary": garment_info["garment_summary"],
                "message": "Virtual Try-On generated successfully.",
            }
        except HTTPException:
            await CreditService.refund_credits(db, user_id=str(user_id), action="ai_photoshop", job_id=job_id)
            raise
        except Exception as err:
            logger.error(f"Virtual Try-On generation failed: {err}", exc_info=True)
            await CreditService.refund_credits(db, user_id=str(user_id), action="ai_photoshop", job_id=job_id)
            raise HTTPException(
                status_code=500,
                detail=f"Failed to generate Virtual Try-On (credits have been refunded): {err}"
            )

    @staticmethod
    async def generate_ai_avatar(
        db,
        user_id: str,
        person_bytes: bytes,
        prompt_text: str,
        aspect_ratio: str = "1:1",
        style_mode: str = "realistic",
    ) -> Dict[str, Any]:
        """
        Generates a custom AI Avatar matching the user's exact face identity from their
        uploaded selfie and custom style/scene prompt.
        """
        clean_prompt = (prompt_text or "").strip()
        if not clean_prompt:
            raise HTTPException(status_code=400, detail="Please enter a prompt or select a style for your AI Avatar.")

        person_png = _to_png_bytes(person_bytes, max_dim=1280)
        person_info = await TryOnAvatarService.inspect_person_image(person_png)

        await SubscriptionService.check_feature_access(db, str(user_id), "ai_photoshop")
        await CreditService.check_credits(db, str(user_id), "ai_photoshop")

        job_id = f"avatar_{uuid.uuid4().hex[:12]}"
        await CreditService.deduct_credits(db, str(user_id), "ai_photoshop")

        size_map = {
            "1:1": "1024x1024",
            "4:5": "1024x1536",
            "9:16": "1024x1536",
            "16:9": "1536x1024",
        }
        target_size = size_map.get(aspect_ratio, "1024x1024")

        style_instructions = {
            "realistic": "Photorealistic DSLR camera portrait, natural skin texture, authentic commercial lighting.",
            "3d_cartoon": "High-end 3D animated Pixar/Disney style character portrait, smooth stylized lighting, expressive eyes, while keeping exact facial likeness.",
            "anime": "Clean high-detail modern anime character portrait, crisp cel shading and vibrant lighting, while preserving exact facial features and hair.",
            "cyberpunk": "Futuristic cyberpunk neon portrait with dramatic magenta and cyan rim lighting, cinematic sci-fi atmosphere, exact facial likeness.",
            "oil_painting": "Classic museum-grade digital oil painting portrait with rich brushstrokes and warm chiaroscuro lighting, exact facial likeness.",
        }
        style_desc = style_instructions.get((style_mode or "realistic").lower(), style_instructions["realistic"])

        try:
            full_prompt = (
                f"Create a high-resolution AI Avatar portrait of the exact person in the reference image. "
                f"CRITICAL IDENTITY LOCK: Preserve the person's exact facial structure, eyes, nose, lips, jawline, skin tone, hair, and likeness ({person_info['person_summary']}) 100% faithfully. "
                f"Art Style: {style_desc} "
                f"Requested Avatar Look & Scene: {clean_prompt}. "
                f"Crisp detail, zero facial distortion."
            )

            provider = OpenAIProvider()
            preferred_model = getattr(settings, "OPENAI_IMAGE_MODEL", "gpt-image-1") or "gpt-image-1"
            try:
                res = await provider.edit_image(
                    image=person_png,
                    prompt=full_prompt,
                    size=target_size,
                    model=preferred_model,
                    input_fidelity="high",
                    quality="high",
                )
            except Exception as size_err:
                logger.warning(f"Avatar edit fallback to 1024x1024: {size_err}")
                res = await provider.edit_image(
                    image=person_png,
                    prompt=full_prompt,
                    size="1024x1024",
                    input_fidelity="high",
                )

            raw_bytes = await _extract_image_bytes_from_result(res)
            filename, rel_url = await _save_generated_jpeg(raw_bytes, "avatar")
            _, person_rel_url = await _save_generated_jpeg(person_png, "avatar_person")
            public_url = settings.get_public_url(rel_url)

            image_id = f"avatar_{uuid.uuid4().hex[:12]}"
            now = datetime.now(timezone.utc)
            await db["photoshoot_images"].insert_one({
                "image_id": image_id,
                "user_id": str(user_id),
                "session_id": job_id,
                "image_type": "ai_avatar",
                "style_applied": clean_prompt[:80],
                "prompt": clean_prompt,
                "aspect_ratio": aspect_ratio or "1:1",
                "style_mode": style_mode or "realistic",
                "filename": filename,
                "url": rel_url,
                "public_url": public_url,
                "person_image_url": person_rel_url,
                "is_saved": False,
                "created_at": now,
            })

            try:
                from app.api.endpoints.admin_suite import _clear_admin_cache
                _clear_admin_cache("photoshoot_full")
            except Exception:
                pass

            return {
                "success": True,
                "image_id": image_id,
                "url": public_url,
                "prompt_used": clean_prompt,
                "message": "AI Avatar generated successfully.",
            }
        except HTTPException:
            await CreditService.refund_credits(db, user_id=str(user_id), action="ai_photoshop", job_id=job_id)
            raise
        except Exception as err:
            logger.error(f"AI Avatar generation failed: {err}", exc_info=True)
            await CreditService.refund_credits(db, user_id=str(user_id), action="ai_photoshop", job_id=job_id)
            raise HTTPException(
                status_code=500,
                detail=f"Failed to generate AI Avatar (credits have been refunded): {err}"
            )

    @staticmethod
    async def save_to_content_library(
        db,
        user_id: str,
        image_id: str,
        title: Optional[str] = None,
        caption: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Saves a generated AI Avatar or Virtual Try-On image directly to `contents` (Content Library)."""
        img_doc = await db["photoshoot_images"].find_one({"image_id": image_id, "user_id": str(user_id)})
        if not img_doc:
            raise HTTPException(status_code=404, detail="Generated image not found.")

        rel_or_pub = img_doc.get("public_url") or img_doc.get("url") or ""
        public_url = settings.get_public_url(rel_or_pub) if rel_or_pub.startswith("/") else rel_or_pub
        now = datetime.now(timezone.utc)

        await db["photoshoot_images"].update_one(
            {"image_id": image_id},
            {"$set": {"is_saved": True}}
        )

        existing_content = await db["contents"].find_one({
            "user_id": str(user_id),
            "source_image_id": image_id,
        })
        if existing_content:
            return {
                "success": True,
                "content_id": str(existing_content["_id"]),
                "image_url": existing_content.get("image_url") or public_url,
                "message": "Already saved in Content Library.",
            }

        is_tryon = img_doc.get("image_type") == "virtual_tryon"
        doc_title = (title or "").strip() or (
            f"Virtual Try-On — {img_doc.get('style_applied', 'Look')}"
            if is_tryon
            else f"AI Avatar — {img_doc.get('style_applied', 'Portrait')[:40]}"
        )
        doc_caption = (caption or "").strip() or (
            f"Check out this new look! ✨ #VirtualTryOn #Fashion #Style"
            if is_tryon
            else f"New AI Avatar look! ✨ #AIAvatar #Portrait #Style"
        )

        content_doc = {
            "user_id": str(user_id),
            "created_by_user_id": str(user_id),
            "title": doc_title,
            "type": "Instagram Post",
            "platform": "Instagram",
            "language": "English",
            "tone": "Engaging",
            "caption": doc_caption,
            "hashtags": ["#aiavatar", "#virtualtryon", "#trending"] if is_tryon else ["#aiavatar", "#portrait", "#trending"],
            "status": "Draft",
            "image_url": public_url,
            "imageUrl": public_url,
            "media_url": public_url,
            "source_image_id": image_id,
            "created_at": now,
            "updated_at": now,
        }
        res = await db["contents"].insert_one(content_doc)
        return {
            "success": True,
            "content_id": str(res.inserted_id),
            "image_url": public_url,
            "message": "Saved to Content Library successfully.",
        }

    @staticmethod
    async def get_studio_history(
        db,
        user_id: str,
        image_type: str,
        limit: int = 30,
    ) -> Dict[str, Any]:
        """Returns recent generated AI Avatar or Virtual Try-On images for the user."""
        allowed_type = "virtual_tryon" if image_type == "virtual_tryon" else "ai_avatar"
        cap = max(1, min(limit, 50))
        cursor = (
            db["photoshoot_images"]
            .find({"user_id": str(user_id), "image_type": allowed_type})
            .sort("created_at", -1)
            .limit(cap)
        )
        docs = await cursor.to_list(length=cap)
        items = []
        for d in docs:
            rel_or_pub = d.get("url") or d.get("public_url") or ""
            if isinstance(rel_or_pub, str) and "ngrok" in rel_or_pub and "/uploads/" in rel_or_pub:
                rel_or_pub = "/uploads/" + rel_or_pub.split("/uploads/", 1)[1]
            pub_url = settings.get_public_url(rel_or_pub) if rel_or_pub.startswith("/") else rel_or_pub
            created_at = d.get("created_at")
            items.append({
                "image_id": d.get("image_id"),
                "url": pub_url,
                "style_applied": d.get("style_applied") or ("Try-On" if allowed_type == "virtual_tryon" else "AI Avatar"),
                "is_saved": bool(d.get("is_saved")),
                "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at or ""),
            })
        return {"success": True, "items": items}
