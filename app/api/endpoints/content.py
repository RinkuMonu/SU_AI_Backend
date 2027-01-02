import os
import uuid
import logging
import traceback
from pathlib import Path
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from bson import ObjectId
from app.ai.providers.openai_provider import (
    OpenAIServiceError,
    OpenAIQuotaExceededError,
    OpenAIModelUnavailableError
)

logger = logging.getLogger(__name__)

def _sanitize_doc(obj):
    if isinstance(obj, ObjectId):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _sanitize_doc(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_doc(item) for item in obj]
    return obj

from app.core.security import get_current_user
from app.core.config import settings
from app.core.database import get_database
from app.schemas.content import (
    GenerateContentRequest,
    GeneratePostRequest,
    GeneratedContentResponse,
    GeneratedPost,
    ReframePostRequest,
)
from app.ai.services.post_generation import PostGenerationService
from app.services.business_service import BusinessService
from app.services.brand_service import get_brand_kit
from app.services.product_service import get_products, serialize_product
from datetime import datetime, timezone
from app.services.content_service import ContentService
from app.services.credit_service import CreditService
from app.services.subscription_service import SubscriptionService
from app.services.plan_onboarding_service import QUALIFYING_PAID_PLANS


router = APIRouter(
    prefix="/api/v1/content",
    tags=["Content"]
)

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/jpg"}
ALLOWED_VIDEO_TYPES = {"video/mp4", "video/quicktime", "video/webm", "video/x-matroska", "video/mpeg"}
ALLOWED_MEDIA_TYPES = ALLOWED_IMAGE_TYPES | ALLOWED_VIDEO_TYPES

MAX_IMAGE_SIZE_BYTES = 25 * 1024 * 1024   # 25 MB
MAX_VIDEO_SIZE_BYTES = 100 * 1024 * 1024  # 100 MB for reels
MIN_MEDIA_SIZE_BYTES = 100               # 100 bytes

def _infer_media_ext(filename: str, content_type: str) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext in [".jpg", ".jpeg", ".png", ".webp", ".mp4", ".mov", ".webm", ".mkv"]:
        return ext
    ct = (content_type or "").lower()
    if "png" in ct:
        return ".png"
    if "webp" in ct:
        return ".webp"
    if "mp4" in ct:
        return ".mp4"
    if "quicktime" in ct or "mov" in ct:
        return ".mov"
    if "webm" in ct:
        return ".webm"
    return ".jpg"


# ============================================================================
# 1. FILE UPLOADS (SINGLE & MULTIPLE PRODUCT IMAGES)
# ============================================================================

@router.post("/upload-images")
async def upload_multiple_product_images(
    files: List[UploadFile] = File(...),
    current_user=Depends(get_current_user),
):
    """Securely uploads and validates multiple authentic product images."""
    if not files:
        raise HTTPException(status_code=400, detail="No image files provided for upload.")

    dest_dir = Path("uploads") / "products"
    dest_dir.mkdir(parents=True, exist_ok=True)
    uploaded = []

    for file in files:
        if file.content_type not in ALLOWED_IMAGE_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid image format '{file.content_type}' for '{file.filename}'. Supported: JPEG, PNG, WebP."
            )

        content = await file.read()
        if len(content) > MAX_IMAGE_SIZE_BYTES:
            raise HTTPException(
                status_code=400,
                detail=f"Image '{file.filename}' exceeds maximum allowed size of 15MB."
            )

        if len(content) < MIN_IMAGE_SIZE_BYTES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid or empty image file '{file.filename}'."
            )

        ext = Path(file.filename or "image.jpg").suffix.lower()
        if ext not in [".jpg", ".jpeg", ".png", ".webp"]:
            ext = ".jpg"

        filename = f"prod_{uuid.uuid4().hex[:12]}{ext}"
        dest_path = dest_dir / filename

        with open(dest_path, "wb") as f:
            f.write(content)

        from app.services.media_store import save_media_to_db
        await save_media_to_db(f"products/{filename}", content, content_type=file.content_type)

        public_url = settings.get_public_url(f"/uploads/products/{filename}")
        uploaded.append({
            "image_id": filename,
            "image_url": public_url,
            "filename": filename,
            "original_filename": file.filename,
            "size_bytes": len(content),
            "content_type": file.content_type,
        })

    return {
        "success": True,
        "count": len(uploaded),
        "data": uploaded,
        "image_urls": [u["image_url"] for u in uploaded],
    }


@router.post("/upload-image")
async def upload_single_media_asset(
    file: UploadFile = File(...),
    current_user=Depends(get_current_user),
):
    """Securely uploads and validates an authentic product image or video reel."""
    ct = (file.content_type or "").split(";")[0].strip().lower()
    ext = _infer_media_ext(file.filename or "", ct)
    is_video = ct in ALLOWED_VIDEO_TYPES or ext in [".mp4", ".mov", ".webm", ".mkv"]

    if not is_video and ct not in ALLOWED_IMAGE_TYPES:
        # Check if ext is allowed image
        if ext not in [".jpg", ".jpeg", ".png", ".webp"]:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid media format '{ct or file.content_type}'. Supported: JPEG, PNG, WebP for posts; MP4, MOV, WebM for reels."
            )

    content = await file.read()
    max_size = MAX_VIDEO_SIZE_BYTES if is_video else MAX_IMAGE_SIZE_BYTES
    if len(content) > max_size:
        limit_mb = max_size // (1024 * 1024)
        raise HTTPException(status_code=400, detail=f"File exceeds maximum allowed size of {limit_mb}MB.")

    if len(content) < MIN_MEDIA_SIZE_BYTES:
        raise HTTPException(status_code=400, detail="Invalid or empty media file.")

    dest_folder = "videos" if is_video else "products"
    dest_dir = Path("uploads") / dest_folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    prefix = "reel" if is_video else "prod"
    filename = f"{prefix}_{uuid.uuid4().hex[:12]}{ext}"
    dest_path = dest_dir / filename

    with open(dest_path, "wb") as f:
        f.write(content)

    from app.services.media_store import save_media_to_db
    await save_media_to_db(f"{dest_folder}/{filename}", content, content_type=ct)

    public_url = settings.get_public_url(f"/uploads/{dest_folder}/{filename}")
    media_type = "video" if is_video else "image"
    return {
        "success": True,
        "media_id": filename,
        "media_url": public_url,
        "url": public_url,
        "image_id": filename,
        "image_url": public_url,
        "video_url": public_url if is_video else None,
        "media_type": media_type,
        "filename": filename,
        "size_bytes": len(content),
        "content_type": ct,
    }


# ============================================================================
# 2. PRODUCT-BASED AI CONTENT GENERATION PIPELINE
# ============================================================================

@router.post("/generate-post")
async def generate_post(
    request: GenerateContentRequest,
    current_user=Depends(get_current_user),
):
    """
    Unified product-based content creation endpoint.
    Supports social media posts, captions, advertisements, and reels.
    Integrates Brand Kit ON/OFF mode and validates ownership and product inputs.
    """
    try:
        db = get_database()
        user_id = str(current_user.id if hasattr(current_user, "id") else current_user["id"])
        workspace_owner_id = str(current_user.get("workspace_owner_id") or user_id) if isinstance(current_user, dict) else user_id
        actor_name = str(current_user.get("fullName") or current_user.get("name") or "User") if isinstance(current_user, dict) else "User"

        # ---------------------------------
        # 0. Credit Check
        # ---------------------------------
        content_type = (request.content_type or "post").strip().lower()
        credit_feature = {
            "reel": "ai_reel",
            "ad": "ai_ad",
            "caption": "ai_caption",
            "micro_copy": "ai_caption",
            "reel_script": "ai_caption",
            "social_copy": "ai_caption",
        }.get(content_type, "ai_post")
        subscription = await SubscriptionService.get_or_create_subscription(db, workspace_owner_id)
        plan_id = (subscription.get("plan_id") or "FREE").upper().strip()
        if plan_id == "FREE":
            if credit_feature not in {"ai_post", "ai_caption", "ai_reel"}:
                raise HTTPException(
                    status_code=403,
                    detail="FEATURE_NOT_AVAILABLE: This content type is not included in the Free plan.",
                )
        else:
            await SubscriptionService.check_feature_access(db, workspace_owner_id, credit_feature)

        usage_type = "reel" if credit_feature == "ai_reel" else "post"
        await SubscriptionService.check_usage_limit(db, workspace_owner_id, usage_type)
        await CreditService.check_credits(db, user_id, credit_feature)

        # ---------------------------------
        # 1. Resolve Business
        # ---------------------------------
        business = await BusinessService.get_business_by_owner(workspace_owner_id)

        if not business:
            from app.schemas.business import BusinessCreate
            default_biz = BusinessCreate(
                name="My Business",
                industry="Retail",
                description="Default business created automatically.",
                target_audience="General audience",
                category="General",
                location="Online"
            )
            business = await BusinessService.create_business(workspace_owner_id, default_biz)

        # ---------------------------------
        # 2. Resolve Brand Kit (ON vs OFF)
        # ---------------------------------
        brand = None
        manual_brand = None

        if request.use_brand_kit:
            from app.services.brand_service import resolve_user_brand_config
            brand = await resolve_user_brand_config(
                db=db,
                user_id=workspace_owner_id,
                business_id=str(business.id),
                require_usable=True,
                brand_kit_id=getattr(request, "brand_kit_id", None),
            )
        else:
            # User provided manual branding settings
            manual_brand = {
                "brand_name": request.brand_name,
                "brand_voice": request.brand_voice or request.tone,
                "brand_colors": request.brand_colors,
                "target_audience": request.target_audience,
                "tone": request.tone,
                "cta": request.cta,
            }

        # ---------------------------------
        # 3. Resolve Products & Ownership Validation
        # ---------------------------------
        products_data = []
        target_ids = []

        if request.product_ids:
            target_ids.extend([pid.strip() for pid in request.product_ids if pid and pid.strip()])
        elif request.product_id and request.product_id.strip():
            target_ids.append(request.product_id.strip())

        for pid in target_ids:
            product_doc = None

            if ObjectId.is_valid(pid):
                # Check products collection
                found_doc = await db["products"].find_one({"_id": ObjectId(pid)})
                if found_doc:
                    # Validate ownership
                    doc_biz_id = str(found_doc.get("business_id"))
                    if doc_biz_id != str(business.id):
                        raise HTTPException(
                            status_code=403,
                            detail=f"Access denied: Product '{pid}' belongs to another business."
                        )
                    product_doc = found_doc
                else:
                    # Check fashion_products collection
                    fdoc = await db["fashion_products"].find_one({"_id": ObjectId(pid)})
                    if fdoc:
                        product_doc = {
                            "_id": str(fdoc["_id"]),
                            "id": str(fdoc["_id"]),
                            "name": fdoc.get("name"),
                            "category": fdoc.get("category", "Fashion & Apparel"),
                            "description": fdoc.get("description", ""),
                            "price": fdoc.get("price", 0),
                            "image_url": fdoc.get("image_url"),
                            "images": [fdoc.get("image_url")] if fdoc.get("image_url") else []
                        }
            else:
                # Custom product_id or exact name lookup within the user's business
                product_doc = await db["products"].find_one({
                    "business_id": ObjectId(str(business.id)) if ObjectId.is_valid(str(business.id)) else str(business.id),
                    "$or": [
                        {"product_id": pid},
                        {"name": pid}
                    ]
                })

            if product_doc:
                products_data.append(serialize_product(product_doc))
            elif not request.product_name:
                # If a specific product_id was requested but does not exist and no direct product details were given
                raise HTTPException(
                    status_code=404,
                    detail=f"Product '{pid}' not found."
                )

        # ---------------------------------
        # 4. Integrate Direct Product Details
        # ---------------------------------
        if request.product_name:
            direct_product = {
                "name": request.product_name,
                "description": request.product_description or "",
                "price": request.price or 0,
                "sale_price": request.sale_price,
                "category": request.category or "General",
                "features": request.features or [],
                "images": request.product_images or [],
                "image_url": request.product_images[0] if request.product_images else None,
            }
            if products_data:
                # Augment existing product with provided overrides
                products_data[0].update({k: v for k, v in direct_product.items() if v is not None and v != ""})
            else:
                products_data.append(direct_product)

        # Fallback to business catalogue only if no product or custom input was provided
        has_custom_input = bool(request.additional_instruction or request.reference_images or request.product_images)
        has_requested_products = bool(target_ids or request.product_name)

        if not products_data and not has_requested_products and not has_custom_input:
            all_products = await get_products(db, str(business.id))
            if all_products:
                products_data.append(all_products[0])

        # Primary product context (defaults to empty dict if generating general brand/business content)
        product = products_data[0] if products_data else {}

        # Validate referenced local images exist on disk
        all_image_refs = (request.product_images or []) + (request.reference_images or [])
        for img_ref in all_image_refs:
            if img_ref and not img_ref.startswith("data:") and "uploads/" in img_ref:
                is_external_url = (img_ref.startswith("http://") or img_ref.startswith("https://")) and not ("localhost" in img_ref or "127.0.0.1" in img_ref)
                if not is_external_url:
                    rel_part = img_ref.split("uploads/")[-1].split("?")[0]
                    local_path = os.path.join(os.getcwd(), "uploads", rel_part)
                    if not os.path.exists(local_path):
                        from app.services.media_store import restore_media_from_db
                        restored = await restore_media_from_db(rel_part)
                        if not restored or not os.path.exists(local_path):
                            logger.warning(f"Referenced local image '{rel_part}' missing on disk/DB; continuing with available context.")

        from app.ai.prompts.language_utils import detect_prompt_language
        effective_language = detect_prompt_language(
            request.additional_instruction or request.product_description or request.product_name,
            request.language,
        )

        # ---------------------------------
        # 5. Handle Content Types
        # ---------------------------------
        clean_type = (request.content_type or "post").lower()

        if clean_type == "reel":
            from app.schemas.reel import GenerateReelRequest
            from app.services.reel_service import ReelService

            primary_img = (request.product_images[0] if request.product_images else product.get("image_url"))
            reel_request = GenerateReelRequest(
                product_id=request.product_id or product.get("id") or "general",
                product_name=product.get("name") or request.product_name or "Commercial Product",
                product_description=product.get("description") or request.product_description,
                category=product.get("category") or request.category,
                price=product.get("price") or request.price or 99.99,
                image_url=primary_img,
                creation_mode="product_image" if primary_img else "text_prompt",
                aspect_ratio=getattr(request, "aspect_ratio", None) or "9:16",
                duration=getattr(request, "duration", None) or 15,
                use_brand_kit=request.use_brand_kit,
                brand_kit_id=getattr(request, "brand_kit_id", None),
                language=effective_language,
                prompt=request.additional_instruction,
            )

            reel_svc = ReelService(db)
            job_id = await reel_svc.create_reel_job(
                user_id=workspace_owner_id,
                business_id=str(business.id),
                request=reel_request,
                product=product,
                brand=brand or {},
            )
            await CreditService.deduct_credits(db, user_id, credit_feature)
            await SubscriptionService.increment_usage(db, workspace_owner_id, usage_type)
            return {
                "success": True,
                "job_id": job_id,
                "status": "queued",
                "data": {"job_id": job_id, "status": "queued"},
            }

        # Generate Post / Caption / Advertisement via PostGenerationService
        service = PostGenerationService()
        generated = await service.generate_post(
            business=business.model_dump(mode="json") if hasattr(business, "model_dump") else dict(business),
            brand=brand,
            product=product,
            products=products_data,
            platform=request.platform,
            objective=request.objective,
            language=effective_language,
            additional_instruction=request.additional_instruction,
            reference_images=request.reference_images or [],
            product_images=request.product_images or [],
            use_brand_kit=request.use_brand_kit,
            manual_brand=manual_brand,
            content_type=clean_type,
            aspect_ratio=request.aspect_ratio or "1:1",
        )

        # ---------------------------------
        # 6. Add metadata & Save to DB
        # ---------------------------------
        generated["product_id"] = request.product_id
        generated["product_ids"] = target_ids
        generated["product_details"] = product
        generated["content_type"] = clean_type
        generated["platform"] = request.platform
        if (request.objective or "").strip().lower() in ("", "auto", "brand_awareness") and generated.get("detected_intent"):
            generated["objective"] = generated["detected_intent"]
        else:
            generated["objective"] = request.objective
        generated["use_brand_kit"] = request.use_brand_kit
        generated["brand_kit_applied"] = bool(request.use_brand_kit and brand)
        generated["created_by_user_id"] = user_id
        generated["created_by_name"] = actor_name

        # Save to database
        content_svc = ContentService(db)
        saved_doc = await content_svc.save_generated_post(
            user_id=workspace_owner_id,
            business_id=str(business.id),
            payload=generated
        )

        generated["_id"] = str(saved_doc["_id"])
        generated["id"] = str(saved_doc["_id"])

        # Deduct credits after successful generation
        await CreditService.deduct_credits(db, user_id, credit_feature)
        await SubscriptionService.increment_usage(db, workspace_owner_id, usage_type)

        from app.services.notification_helper import notify_user
        await notify_user(
            user_id=user_id,
            notif_type="ai_post",
            title="AI Post Ready",
            message=f"Your {clean_type} for {request.platform} has been generated.",
            action_url="/ai-post",
            dedupe_key=f"post_{generated['id']}",
            db=db,
        )

        return {
            "success": True,
            "data": _sanitize_doc(generated)
        }
    except HTTPException:
        raise
    except OpenAIQuotaExceededError as qe:
        logger.error(f"OpenAI Quota Exceeded in generate_post: {qe}")
        raise HTTPException(
            status_code=402,
            detail="AI credits exhausted. Your OpenAI account has run out of credits. Please add funds to your OpenAI billing balance at platform.openai.com/settings/organization/billing to generate posts and images."
        )
    except OpenAIModelUnavailableError as me:
        logger.error(f"OpenAI Model Unavailable in generate_post: {me}")
        raise HTTPException(
            status_code=503,
            detail="Configured OpenAI model is temporarily unavailable. Please retry shortly."
        )
    except OpenAIServiceError as oe:
        logger.error(f"OpenAI Service Error in generate_post: {oe}")
        raise HTTPException(
            status_code=oe.status_code if oe.status_code != 500 else 502,
            detail=f"AI service error: {oe.message}"
        )
    except Exception as exc:
        logger.error(f"Unhandled error in generate_post: {exc}\n{traceback.format_exc()}")
        raise HTTPException(
            status_code=400,
            detail=f"Unable to generate post: {str(exc)}"
        )


@router.post("/generate-ad")
async def generate_ad_content(
    request: GenerateContentRequest,
    current_user=Depends(get_current_user),
):
    """Dedicated endpoint for product advertisement generation."""
    request.content_type = "ad"
    return await generate_post(request, current_user)


@router.post("/generate-caption")
async def generate_caption_content(
    request: GenerateContentRequest,
    current_user=Depends(get_current_user),
):
    """Dedicated endpoint for product caption generation."""
    request.content_type = "caption"
    return await generate_post(request, current_user)


@router.post("/reframe-post")
async def reframe_post_aspect_ratio(
    request: ReframePostRequest,
    current_user=Depends(get_current_user),
):
    """
    Instantly (<1s) reframes an already-generated post image to 1:1, 9:16, 16:9, or 4:5
    with zero extra credit deduction and full text/subject preservation.
    """
    from app.ai.creative_engine import AspectRatioReframer

    try:
        result = await AspectRatioReframer().reframe(
            image_url=request.image_url,
            target_aspect_ratio=request.target_aspect_ratio,
        )
        if request.content_id and ObjectId.is_valid(request.content_id):
            db = get_database()
            user_id = str(current_user.id if hasattr(current_user, "id") else current_user["id"])
            await db.contents.update_one(
                {"_id": ObjectId(request.content_id), "user_id": user_id},
                {
                    "$set": {
                        "image_url": result["image_url"],
                        "media_url": result["media_url"],
                        "aspect_ratio": result["aspect_ratio"],
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
            )
        return {"success": True, "data": result}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        logger.error(f"Reframe error: {exc}")
        raise HTTPException(status_code=500, detail="Unable to reframe image to selected aspect ratio.")


# ============================================================================
# 3. CONTENT LIBRARY MANAGEMENT
# ============================================================================

def _ensure_public_media_url_sync(raw_url: str) -> str:
    """Converts base64 data:image URLs or relative/PNG/WebP /uploads paths into public HTTPS JPEG URLs."""
    url = str(raw_url or "").strip()
    if not url:
        return ""
    from app.core.config import settings
    if url.startswith("data:image/"):
        try:
            import base64 as _b64
            import io as _io
            from PIL import Image as _PILImage
            _, b64_part = url.split(",", 1)
            img = _PILImage.open(_io.BytesIO(_b64.b64decode(b64_part))).convert("RGB")
            img.thumbnail((1920, 1920))
            rel_dir = os.path.join("uploads", "scheduled")
            os.makedirs(rel_dir, exist_ok=True)
            filename = f"sched_{uuid.uuid4().hex[:12]}.jpg"
            file_path = os.path.join(rel_dir, filename)
            img.save(file_path, format="JPEG", quality=88, optimize=True)
            return settings.get_public_url(f"/uploads/scheduled/{filename}")
        except Exception as conv_err:
            logger.warning(f"Failed converting data URL to public JPEG: {conv_err}")
            return url
    if "/uploads/" in url and url.lower().endswith((".png", ".webp")):
        try:
            from PIL import Image as _PILImage
            rel_sub = url.split("/uploads/", 1)[1]
            local_src = os.path.join("uploads", rel_sub.replace("/", os.sep))
            if os.path.exists(local_src):
                img = _PILImage.open(local_src).convert("RGB")
                img.thumbnail((1920, 1920))
                rel_dir = os.path.join("uploads", "scheduled")
                os.makedirs(rel_dir, exist_ok=True)
                filename = f"sched_{uuid.uuid4().hex[:12]}.jpg"
                file_path = os.path.join(rel_dir, filename)
                img.save(file_path, format="JPEG", quality=88, optimize=True)
                return settings.get_public_url(f"/uploads/scheduled/{filename}")
        except Exception as conv_err:
            logger.warning(f"Failed converting local image to JPEG: {conv_err}")
    if url.startswith("/uploads/"):
        return settings.get_public_url(url)
    return url


async def _sync_scheduled_post_queue(db, doc: dict, user_id: str, business_id: str):
    """Syncs Scheduled `contents` entries into `post_queue` and registers exact-time DateTriggers."""
    from datetime import datetime, timezone
    from app.services.scheduler_service import scheduler_service

    content_id = str(doc.get("_id") or doc.get("id") or "").strip()
    if not content_id:
        return

    status_val = str(doc.get("status") or "").strip().lower()
    raw_dt = doc.get("scheduledAt") or doc.get("scheduled_at") or doc.get("scheduled_for")

    if status_val == "scheduled" and raw_dt:
        try:
            if isinstance(raw_dt, datetime):
                scheduled_for = raw_dt if raw_dt.tzinfo else raw_dt.replace(tzinfo=timezone.utc)
            else:
                scheduled_for = datetime.fromisoformat(str(raw_dt).replace("Z", "+00:00"))
                if scheduled_for.tzinfo is None:
                    scheduled_for = scheduled_for.replace(tzinfo=timezone.utc)
        except Exception:
            return

        platform = str(doc.get("platform") or "instagram").strip().lower()
        doc_type = str(doc.get("type") or doc.get("content_type") or "").lower()
        raw_media_url = str(doc.get("video_url") or doc.get("media_url") or doc.get("imageUrl") or doc.get("image_url") or "").strip()
        is_video = (
            "reel" in doc_type
            or "video" in doc_type
            or raw_media_url.lower().endswith((".mp4", ".mov", ".webm", ".mkv"))
        )
        media_url = raw_media_url if is_video else _ensure_public_media_url_sync(raw_media_url)
        media_type = "reel" if is_video else "image"
        hashtags = doc.get("hashtags") or []
        tags_str = " ".join(t if str(t).startswith("#") else f"#{t}" for t in hashtags if t) if isinstance(hashtags, list) else ""
        caption = str(doc.get("caption") or "").strip()
        full_caption = f"{caption}\n\n{tags_str}".strip() if tags_str and tags_str not in caption else caption

        now = datetime.now(timezone.utc)
        queue_payload = {
            "content_id": content_id,
            "user_id": user_id,
            "business_id": business_id or user_id,
            "platform": platform,
            "media_type": media_type,
            "caption": full_caption,
            "image_url": "" if is_video else media_url,
            "video_url": media_url if is_video else "",
            "scheduled_for": scheduled_for,
            "status": "pending",
            "error_message": None,
            "updated_at": now,
        }

        existing_q = await db["post_queue"].find_one({"content_id": content_id})
        if existing_q:
            await db["post_queue"].update_one(
                {"_id": existing_q["_id"]},
                {"$set": queue_payload},
            )
            queue_id = str(existing_q["_id"])
        else:
            queue_payload["created_at"] = now
            res_q = await db["post_queue"].insert_one(queue_payload)
            queue_id = str(res_q.inserted_id)

        scheduler_service.schedule_exact_post(queue_id, scheduled_for)
    else:
        existing_q = await db["post_queue"].find_one({"content_id": content_id, "status": "pending"})
        if existing_q:
            await db["post_queue"].delete_one({"_id": existing_q["_id"]})
            scheduler_service.cancel_exact_post(str(existing_q["_id"]))


@router.post("/upload-media")
async def upload_scheduled_media(
    file: UploadFile = File(...),
    current_user=Depends(get_current_user),
):
    """Uploads an image or video for scheduled posting and returns a public URL."""
    from app.core.config import settings
    from app.services.media_store import save_file_to_db

    ext = Path(file.filename or "media.bin").suffix.lower()
    allowed_exts = {".jpg", ".jpeg", ".png", ".webp", ".mp4", ".mov", ".webm", ".mkv"}
    if ext not in allowed_exts:
        raise HTTPException(status_code=400, detail="Unsupported media format.")

    data = await file.read()
    if len(data) > 60 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File size exceeds 60MB limit.")

    rel_dir = os.path.join("uploads", "scheduled")
    os.makedirs(rel_dir, exist_ok=True)
    image_exts = {".jpg", ".jpeg", ".png", ".webp"}
    if ext in image_exts:
        try:
            import io as _io
            from PIL import Image as _PILImage
            img = _PILImage.open(_io.BytesIO(data)).convert("RGB")
            img.thumbnail((1920, 1920))
            filename = f"sched_{uuid.uuid4().hex[:12]}.jpg"
            file_path = os.path.join(rel_dir, filename)
            img.save(file_path, format="JPEG", quality=88, optimize=True)
            saved_ct = "image/jpeg"
        except Exception:
            filename = f"sched_{uuid.uuid4().hex[:12]}{ext}"
            file_path = os.path.join(rel_dir, filename)
            with open(file_path, "wb") as f:
                f.write(data)
            saved_ct = file.content_type or "application/octet-stream"
    else:
        filename = f"sched_{uuid.uuid4().hex[:12]}{ext}"
        file_path = os.path.join(rel_dir, filename)
        with open(file_path, "wb") as f:
            f.write(data)
        saved_ct = file.content_type or "application/octet-stream"

    try:
        await save_file_to_db(file_path, content_type=saved_ct)
    except Exception:
        pass

    public_url = settings.get_public_url(f"/uploads/scheduled/{filename}")
    return {"success": True, "url": public_url}


@router.put("/update")
@router.put("/{content_id}")
@router.patch("/{content_id}")
async def save_content(
    content: dict,
    content_id: Optional[str] = None,
    current_user=Depends(get_current_user),
):
    """
    Saves edits against the correct post in place without creating unintentional duplicates.
    Enforces user ownership and plan entitlements on locked posts.
    """
    db = get_database()
    user_id = str(current_user.id if hasattr(current_user, "id") else current_user["id"])
    workspace_owner_id = str(current_user.get("workspace_owner_id") or user_id) if isinstance(current_user, dict) else user_id
    business = await BusinessService.get_business_by_owner(workspace_owner_id)
    business_id = str(business.id) if business else None

    now = datetime.now(timezone.utc)
    if content_id and content_id.strip() == "update":
        content_id = None

    target_id = (
        content_id or
        content.get("_id") or
        content.get("id") or
        content.get("content_id") or
        content.get("post_id")
    )

    if target_id and str(target_id).strip():
        target_str = str(target_id).strip()
        if not ObjectId.is_valid(target_str):
            raise HTTPException(status_code=400, detail="Invalid post ID format")

        obj_id = ObjectId(target_str)
        existing = await db["contents"].find_one({"_id": obj_id})
        if not existing:
            raise HTTPException(status_code=404, detail="Post not found")

        # Strict ownership authorization: ensure user or workspace owns this post
        doc_user_id = str(existing.get("user_id", ""))
        doc_creator_id = str(existing.get("created_by_user_id", ""))
        doc_business_id = str(existing.get("business_id", ""))
        is_owner = (
            (doc_user_id in {user_id, workspace_owner_id})
            or (doc_creator_id == user_id)
            or (business_id and doc_business_id == business_id)
        )
        if not is_owner:
            raise HTTPException(status_code=403, detail="You do not have permission to modify this post.")

        # Entitlement check: if post is locked, user must have an active paid plan
        if existing.get("is_locked", False):
            sub = await SubscriptionService.get_or_create_subscription(db, workspace_owner_id)
            plan_id = str(sub.get("plan_id", "FREE")).upper()
            sub_status = sub.get("status", "active")
            is_paid = (plan_id in QUALIFYING_PAID_PLANS) and (sub_status == "active")
            if not is_paid:
                raise HTTPException(
                    status_code=403,
                    detail="This post is locked and requires an active Starter or Pro subscription plan to edit."
                )

        # Update post in place without creating duplicates
        update_fields = dict(content)
        for k in ["_id", "id", "content_id", "post_id"]:
            update_fields.pop(k, None)

        next_status = str(update_fields.get("status") if "status" in update_fields else existing.get("status") or "").strip().lower()
        if next_status == "scheduled" and isinstance(current_user, dict) and current_user.get("is_team_member") and not current_user.get("can_publish"):
            raise HTTPException(
                status_code=403,
                detail="Draft-Only mode: Ask your Business Owner to enable publishing permission.",
            )

        update_fields["updated_at"] = now
        # Normalize base64/relative image URLs to public HTTPS JPEG URLs
        for img_key in ("image_url", "imageUrl", "media_url"):
            val = update_fields.get(img_key)
            if isinstance(val, str) and (val.startswith("data:image/") or val.startswith("/uploads/")):
                update_fields[img_key] = _ensure_public_media_url_sync(val)

        # Keep media_url and image_url in sync
        if update_fields.get("image_url") and not update_fields.get("media_url"):
            update_fields["media_url"] = update_fields["image_url"]
        elif update_fields.get("media_url") and not update_fields.get("image_url"):
            update_fields["image_url"] = update_fields["media_url"]

        await db["contents"].update_one(
            {"_id": obj_id},
            {"$set": update_fields}
        )

        existing.update(update_fields)
        existing["_id"] = str(obj_id)
        existing["id"] = str(obj_id)
        await _sync_scheduled_post_queue(db, existing, workspace_owner_id, business_id or "")
        return {"success": True, "data": existing, "message": "Post updated successfully"}

    else:
        # Create new content item
        clean_doc = dict(content)
        for k in ["_id", "id", "content_id", "post_id"]:
            clean_doc.pop(k, None)

        next_status = str(clean_doc.get("status") or "").strip().lower()
        if next_status == "scheduled" and isinstance(current_user, dict) and current_user.get("is_team_member") and not current_user.get("can_publish"):
            raise HTTPException(
                status_code=403,
                detail="Draft-Only mode: Ask your Business Owner to enable publishing permission.",
            )

        clean_doc["user_id"] = str(current_user.get("workspace_owner_id") or user_id)
        clean_doc["created_by_user_id"] = user_id
        clean_doc["created_by_name"] = str(current_user.get("fullName") or current_user.get("name") or "User")
        clean_doc["business_id"] = business_id or ""
        clean_doc["created_at"] = now
        clean_doc["updated_at"] = now
        for img_key in ("image_url", "imageUrl", "media_url"):
            val = clean_doc.get(img_key)
            if isinstance(val, str) and (val.startswith("data:image/") or val.startswith("/uploads/")):
                clean_doc[img_key] = _ensure_public_media_url_sync(val)

        if clean_doc.get("image_url") and not clean_doc.get("media_url"):
            clean_doc["media_url"] = clean_doc["image_url"]
        elif clean_doc.get("media_url") and not clean_doc.get("image_url"):
            clean_doc["image_url"] = clean_doc["media_url"]

        res = await db["contents"].insert_one(clean_doc)
        clean_doc["_id"] = str(res.inserted_id)
        clean_doc["id"] = str(res.inserted_id)
        await _sync_scheduled_post_queue(db, clean_doc, clean_doc["user_id"], business_id or "")
        return {"success": True, "data": clean_doc, "message": "Post created successfully"}


@router.get("")
async def get_contents(
    current_user=Depends(get_current_user),
):
    db = get_database()
    user_id = str(current_user.id if hasattr(current_user, "id") else current_user["id"])
    workspace_owner_id = str(current_user.get("workspace_owner_id") or user_id)
    business = await BusinessService.get_business_by_owner(workspace_owner_id)
    business_id = str(business.id) if business else None

    query = {"$or": [{"user_id": workspace_owner_id}, {"created_by_user_id": user_id}]}
    if business_id:
        query["$or"].append({"business_id": business_id})

    cursor = db["contents"].find(query).sort("created_at", -1)

    contents = []
    async for item in cursor:
        if "_id" in item:
            item["_id"] = str(item["_id"])
            item["id"] = str(item["_id"])
        for field in ("image_url", "imageUrl", "media_url"):
            val = item.get(field)
            if isinstance(val, str) and val:
                if "ngrok" in val and "/uploads/" in val:
                    val = "/uploads/" + val.split("/uploads/", 1)[1]
                if val.startswith("/"):
                    item[field] = settings.get_public_url(val)
        contents.append(item)

    return {"success": True, "data": contents}


@router.get("/{content_id}")
async def get_single_content(
    content_id: str,
    current_user=Depends(get_current_user),
):
    """
    Retrieves a single generated post asset by ID with strict ownership authorization
    and plan entitlement checks. Returns all fields needed to prepopulate the editor.
    """
    db = get_database()
    user_id = str(current_user.id if hasattr(current_user, "id") else current_user["id"])
    workspace_owner_id = str(current_user.get("workspace_owner_id") or user_id) if isinstance(current_user, dict) else user_id
    business = await BusinessService.get_business_by_owner(workspace_owner_id)
    business_id = str(business.id) if business else None

    content_svc = ContentService(db)
    doc = await content_svc.get_content_by_id(content_id, business_id=business_id, user_id=user_id)
    if not doc:
        # Check if the document exists under another user to return 403 Forbidden
        if ObjectId.is_valid(content_id):
            other_doc = await db["contents"].find_one({"_id": ObjectId(content_id)})
            if other_doc:
                raise HTTPException(status_code=403, detail="You do not have permission to access this post.")
        raise HTTPException(status_code=404, detail="Post not found")

    # Enforce plan entitlement on locked posts
    if doc.get("is_locked", False):
        sub = await SubscriptionService.get_or_create_subscription(db, user_id)
        plan_id = str(sub.get("plan_id", "FREE")).upper()
        sub_status = sub.get("status", "active")
        is_paid = (plan_id in QUALIFYING_PAID_PLANS) and (sub_status == "active")
        if not is_paid:
            raise HTTPException(
                status_code=403,
                detail="This post is locked and requires an active Starter or Pro subscription plan."
            )

    # Ensure all prepopulation fields are present and synced
    doc["_id"] = str(doc["_id"])
    doc["id"] = str(doc["_id"])
    if not doc.get("image_url") and doc.get("media_url"):
        doc["image_url"] = doc["media_url"]
    elif not doc.get("media_url") and doc.get("image_url"):
        doc["media_url"] = doc["image_url"]
    if not doc.get("caption") and doc.get("primary_text"):
        doc["caption"] = doc["primary_text"]

    return {"success": True, "data": doc}


@router.delete("/{content_id}")
async def delete_content(
    content_id: str,
    current_user=Depends(get_current_user),
):
    db = get_database()
    user_id = str(current_user.id if hasattr(current_user, "id") else current_user["id"])
    workspace_owner_id = str(current_user.get("workspace_owner_id") or user_id) if isinstance(current_user, dict) else user_id
    business = await BusinessService.get_business_by_owner(workspace_owner_id)
    business_id = str(business.id) if business else None

    if not ObjectId.is_valid(content_id):
        raise HTTPException(status_code=400, detail="Invalid ID format")

    obj_id = ObjectId(content_id)
    existing = await db["contents"].find_one({"_id": obj_id})
    if not existing:
        raise HTTPException(status_code=404, detail="Post not found")

    doc_user_id = str(existing.get("user_id", ""))
    doc_business_id = str(existing.get("business_id", ""))
    is_owner = (doc_user_id == user_id) or (business_id and doc_business_id == business_id)
    if not is_owner:
        raise HTTPException(status_code=403, detail="You do not have permission to delete this post.")

    await db["contents"].delete_one({"_id": obj_id})
    try:
        from app.services.scheduler_service import scheduler_service
        existing_q = await db["post_queue"].find_one({"content_id": str(obj_id)})
        if existing_q:
            await db["post_queue"].delete_one({"_id": existing_q["_id"]})
            scheduler_service.cancel_exact_post(str(existing_q["_id"]))
    except Exception:
        pass
    return {"success": True, "message": "Content deleted"}
