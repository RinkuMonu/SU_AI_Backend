from fastapi import APIRouter, Depends, status, File, UploadFile, HTTPException

from app.schemas.brand import (
    BrandCreate,
    BrandUpdate,
    BrandKitSubmission,
    BrandKitStatusResponse,
    BrandKitActionResponse,
    AILogoGenerateRequest,
    AIDescriptionRequest,
    AILogoPromptRequest,
)
from app.schemas.ai import WebsiteAnalysisRequest

from app.services.brand_service import (
    create_brand_kit,
    get_brand_kit,
    get_brand_kit_by_owner,
    get_brand_kits_by_owner,
    get_brand_kit_autofill_data,
    update_brand_kit,
    save_brand_kit_submission,
    get_onboarding_status,
    generate_and_save_ai_logo,
)
from app.services.website_analysis_service import WebsiteAnalysisService

from app.core.config import settings
from app.core.security import get_current_user, require_businessman, CurrentUser
from app.core.database import get_database
from app.services.credit_service import CreditService
from app.services.subscription_service import SubscriptionService
from app.utils.upload import save_image, ALLOWED_EXTENSIONS, MAX_FILE_SIZE



router = APIRouter(
    tags=["Brand Kit"]
)


def _ensure_workspace_owner(current_user: CurrentUser) -> str:
    if current_user.get("is_team_member"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Employees have view-only access to Brand Kit.",
        )
    return str(current_user["id"])


@router.get("/onboarding-status", response_model=BrandKitStatusResponse, operation_id="brand_get_onboarding_status")
async def get_brand_onboarding_status(
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database)
):
    """
    Checks the Brand Kit onboarding status for the authenticated user.
    - If user is Businessman with incomplete/unstarted Brand Kit: returns should_show_modal=True.
    - If user is Businessman with completed Brand Kit: returns should_show_modal=False.
    - If user is Influencer: returns should_show_modal=False, brand_kit_status='not_applicable'.
    """
    return await get_onboarding_status(db, current_user)


@router.post("/draft", response_model=BrandKitActionResponse, operation_id="brand_save_draft")
async def save_draft(
    data: BrandKitSubmission,
    current_user: CurrentUser = Depends(require_businessman),
    db=Depends(get_database)
):
    """
    Saves a partial Brand Kit draft without marking it completed.
    Accepts partial inputs and persists state as 'in_progress'.
    """
    owner_id = _ensure_workspace_owner(current_user)
    submission_dict = data.model_dump(exclude_unset=True)
    brand = await save_brand_kit_submission(db, owner_id, submission_dict, is_draft=True, is_complete_action=False)
    return BrandKitActionResponse(
        success=True,
        message="Brand Kit draft saved successfully",
        brand_kit_status="in_progress",
        brand_kit_completed=False,
        completion_percentage=brand.get("completion_percentage", 0),
        completed_sections=brand.get("completed_sections", []),
        pending_sections=brand.get("pending_sections", []),
        data=brand
    )


@router.post("/submit-kit", response_model=BrandKitActionResponse, operation_id="brand_submit_kit")
async def complete_brand_kit(
    data: BrandKitSubmission,
    current_user: CurrentUser = Depends(require_businessman),
    db=Depends(get_database)
):
    """
    Validates all required Brand Kit fields and marks the Brand Kit completed.
    Returns 422 with field-level errors if any required field is missing.
    """
    owner_id = _ensure_workspace_owner(current_user)
    submission_dict = data.model_dump(exclude_unset=True)
    brand = await save_brand_kit_submission(db, owner_id, submission_dict, is_draft=False, is_complete_action=True)
    from app.services.notification_helper import notify_user
    await notify_user(
        user_id=owner_id,
        notif_type="brand_kit",
        title="Brand Kit Completed",
        message="Your Brand Kit is saved and ready to use across AI Posts and Reels.",
        action_url="/brand",
        db=db,
    )
    return BrandKitActionResponse(
        success=True,
        message="Brand Kit completed successfully",
        brand_kit_status="completed",
        brand_kit_completed=True,
        completion_percentage=brand.get("completion_percentage", 100),
        completed_sections=brand.get("completed_sections", []),
        pending_sections=brand.get("pending_sections", []),
        data=brand
    )


@router.post("", status_code=status.HTTP_201_CREATED, operation_id="brand_create_or_save")
async def create_or_save_brand(
    data: BrandKitSubmission,
    current_user: CurrentUser = Depends(require_businessman),
    db=Depends(get_database)
):
    """
    Unified Brand Kit submission endpoint.
    Supports partial saves without blocking on optional fields.
    If all fields are completed and is_draft is False, marks as completed; otherwise saves in_progress.
    """
    owner_id = _ensure_workspace_owner(current_user)
    submission_dict = data.model_dump(exclude_unset=True)
    is_draft = getattr(data, "is_draft", False)
    brand = await save_brand_kit_submission(db, owner_id, submission_dict, is_draft=is_draft, is_complete_action=False)
    if not is_draft:
        from app.services.notification_helper import notify_user
        await notify_user(
            user_id=owner_id,
            notif_type="brand_kit",
            title="Brand Kit Saved",
            message="Your Brand Kit has been saved successfully.",
            action_url="/brand",
            db=db,
        )
    return {
        "success": True,
        "message": "Brand Kit draft saved successfully" if is_draft else "Brand Kit saved successfully",
        "brand_kit_status": brand.get("brand_kit_status"),
        "brand_kit_completed": brand.get("brand_kit_completed"),
        "completion_percentage": brand.get("completion_percentage", 0),
        "completed_sections": brand.get("completed_sections", []),
        "pending_sections": brand.get("pending_sections", []),
        "data": brand
    }


def _normalize_brand_media(brand: dict | None) -> dict | None:
    if not isinstance(brand, dict):
        return brand
    if isinstance(brand.get("logo_url"), str) and brand["logo_url"]:
        brand["logo_url"] = settings.get_public_url(brand["logo_url"])
    if isinstance(brand.get("product_images"), list):
        brand["product_images"] = [
            settings.get_public_url(u) if isinstance(u, str) and u else u
            for u in brand["product_images"]
        ]
    return brand


@router.get("/list", operation_id="brand_list_my_kits")
@router.get("/all", operation_id="brand_all_my_kits")
async def list_my_brand_kits(
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database)
):
    """
    Lists all Brand Kits created by the authenticated user (newest updated first).
    """
    owner_id = str(current_user.get("workspace_owner_id") or current_user["id"])
    brands = await get_brand_kits_by_owner(db, owner_id)
    if current_user.get("is_team_member"):
        allowed_ids = set(str(x) for x in (current_user.get("allowed_brand_kit_ids") or []) if x)
        if allowed_ids:
            brands = [b for b in brands if str(b.get("id") or b.get("_id") or "") in allowed_ids]
    brands = [_normalize_brand_media(b) for b in brands]
    return {
        "success": True,
        "message": "Brand Kits fetched successfully",
        "data": brands
    }


@router.get("", operation_id="brand_get_my_kit_root")
async def get_my_brand_kit(
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database)
):
    """
    Retrieves the Brand Kit for the authenticated user.
    """
    owner_id = str(current_user.get("workspace_owner_id") or current_user["id"])
    if current_user.get("is_team_member"):
        allowed_ids = set(str(x) for x in (current_user.get("allowed_brand_kit_ids") or []) if x)
        if allowed_ids:
            all_brands = await get_brand_kits_by_owner(db, owner_id)
            filtered = [b for b in all_brands if str(b.get("id") or b.get("_id") or "") in allowed_ids]
            brand = filtered[0] if filtered else None
        else:
            brand = await get_brand_kit_by_owner(db, owner_id)
    else:
        brand = await get_brand_kit_by_owner(db, owner_id)
    brand = _normalize_brand_media(brand)
    return {
        "success": True,
        "message": "Brand Kit fetched successfully",
        "data": brand
    }


@router.put("", operation_id="brand_update_my_kit")
async def update_my_brand(
    data: BrandUpdate,
    current_user: CurrentUser = Depends(require_businessman),
    db=Depends(get_database)
):
    """
    Updates the existing Brand Kit for the authenticated user.
    Preserves existing saved data for omitted fields and recalculates completion.
    """
    owner_id = _ensure_workspace_owner(current_user)
    update_dict = data.model_dump(exclude_unset=True)
    brand = await save_brand_kit_submission(db, owner_id, update_dict, is_draft=False, is_complete_action=False)
    from app.services.notification_helper import notify_user
    await notify_user(
        user_id=owner_id,
        notif_type="brand_kit",
        title="Brand Kit Updated",
        message="Your Brand Kit changes have been saved.",
        action_url="/brand",
        db=db,
    )
    return {
        "success": True,
        "message": "Brand Kit updated successfully",
        "brand_kit_status": brand.get("brand_kit_status"),
        "brand_kit_completed": brand.get("brand_kit_completed"),
        "completion_percentage": brand.get("completion_percentage", 0),
        "completed_sections": brand.get("completed_sections", []),
        "pending_sections": brand.get("pending_sections", []),
        "data": brand
    }


@router.post("/upload-logo", operation_id="brand_upload_logo")
async def upload_brand_logo(
    file: UploadFile = File(...),
    current_user: CurrentUser = Depends(require_businessman)
):
    """
    Uploads a business logo image file with size and extension validation.
    """
    from pathlib import Path
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid file format '{ext}'. Only JPG, JPEG, PNG, and WEBP are supported."
        )

    logo_url = await save_image(file, "brand")
    return {
        "success": True,
        "message": "Brand logo uploaded successfully",
        "data": {
            "logo_url": logo_url
        }
    }


@router.post("/upload-product-image", operation_id="brand_upload_product_image")
async def upload_brand_product_image(
    file: UploadFile = File(...),
    current_user: CurrentUser = Depends(require_businessman)
):
    """
    Uploads a product image for the user's Brand Kit with extension and size validation.
    """
    from pathlib import Path
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid file format '{ext}'. Only JPG, JPEG, PNG, and WEBP are supported."
        )

    image_url = await save_image(file, "products")
    return {
        "success": True,
        "message": "Product image uploaded successfully",
        "data": {
            "image_url": image_url
        }
    }


@router.post("/generate-description", operation_id="brand_generate_description")
async def generate_ai_business_description(
    request: AIDescriptionRequest,
    current_user: CurrentUser = Depends(require_businessman),
):
    """
    Generates a compelling, high-converting business description from the brand's
    entered top details (name, category, sub-category, type, tagline, website).
    """
    from app.services.ai_service import AIService

    name = (request.business_name or "").strip()
    if len(name) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Business name is required to generate a description."
        )

    cat = (request.business_category or "").strip()
    sub = (request.sub_category or "").strip()
    b_type = (request.business_type or "").strip()
    tag = (request.tagline or "").strip()
    web = (request.website or "").strip()

    prompt = (
        f"Write a rich, compelling, detailed brand description of 3 to 4 full sentences "
        f"(strictly between 480 and 680 characters) for the following business:\n"
        f"- Business Name: {name}\n"
        f"- Category: {cat or 'General Business'}\n"
        + (f"- Sub-Category: {sub}\n" if sub else "")
        + (f"- Business Type: {b_type}\n" if b_type else "")
        + (f"- Tagline: {tag}\n" if tag else "")
        + (f"- Website: {web}\n" if web else "")
        + "\nRules: Plain natural prose (NO quotes, NO bullet points, NO hashtags, NO emojis, NO markdown). "
        "Include what the brand offers, its quality standards, customer experience, and unique value proposition so it fills 3 to 4 full lines clearly (480–680 characters)."
    )

    description = ""
    try:
        res = await AIService().generate_text_content(
            prompt=prompt,
            system_instruction="You are an elite brand strategist and copywriter. Output only the clean final 3-4 sentence business description (480-680 characters).",
            options={"temperature": 0.7, "max_tokens": 350},
        )
        description = (res.get("text") or "").strip().strip('"').strip("'")
    except Exception:
        description = ""

    if not description:
        focus = sub or cat or "quality products and services"
        type_part = f" as a trusted {b_type.lower()}" if b_type else ""
        tag_part = f" Guided by our promise — {tag} —" if tag else ""
        description = (
            f"{name} is committed to delivering exceptional {focus.lower()}{type_part} designed for modern customers who value authenticity, precision, and standout quality. "
            f"{tag_part} Every offering combines thoughtful craftsmanship with reliable performance to elevate your everyday experience and exceed expectations. "
            f"From personalized customer care to carefully curated solutions, we focus on building lasting trust, consistent value, and memorable results for every client we serve."
        )

    if len(description) > 950:
        description = description[:945].rsplit(" ", 1)[0].rstrip(",.; ") + "."

    return {
        "success": True,
        "message": "Business description generated successfully",
        "data": {"description": description},
    }


@router.post("/generate-logo-prompt", operation_id="brand_generate_logo_prompt")
async def generate_ai_logo_prompt(
    request: AILogoPromptRequest,
    current_user: CurrentUser = Depends(require_businessman),
):
    """
    Generates an artistic, industry-specific visual theme & symbol prompt for AI Logo generation
    based on the business details already entered in Brand Kit.
    """
    from app.services.ai_service import AIService

    name = (request.business_name or "").strip()
    if len(name) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Business name is required to generate a logo prompt."
        )

    cat = (request.business_category or "").strip()
    sub = (request.sub_category or "").strip()
    b_type = (request.business_type or "").strip()
    tag = (request.tagline or "").strip()
    desc = (request.business_description or "").strip()
    style = (request.style or "minimalist_modern").replace("_", " ")
    tone = (request.tone or "").strip()

    initial = name[0].upper() if name else "B"
    prompt = (
        f"Write a rich, imaginative, graphic-design logo art-direction prompt (2 sentences, 160 to 300 characters) "
        f"to generate a stunning vector brand logo for:\n"
        f"- Brand Name: {name} (initial '{initial}')\n"
        f"- Category: {cat or 'Modern Brand'}\n"
        + (f"- Sub-Category: {sub}\n" if sub else "")
        + (f"- Business Type: {b_type}\n" if b_type else "")
        + (f"- Tagline: {tag}\n" if tag else "")
        + (f"- Description: {desc[:220]}\n" if desc else "")
        + f"- Chosen Logo Style: {style}\n"
        + (f"- Brand Tone: {tone}\n" if tone else "")
        + "\nRules: Describe an iconic symbol/motif + clean typography or stylized monogram + symmetry/geometry + finish. "
        "Output ONLY the prompt text cleanly (no quotes, no markdown, no bullet points, no '#hex' codes, under 320 chars)."
    )

    logo_prompt = ""
    try:
        res = await AIService().generate_text_content(
            prompt=prompt,
            system_instruction="You are an award-winning brand identity director. Output only a concise, vivid logo visual prompt.",
            options={"temperature": 0.75, "max_tokens": 180},
        )
        logo_prompt = (res.get("text") or "").strip().strip('"').strip("'")
    except Exception:
        logo_prompt = ""

    if not logo_prompt:
        domain = sub or cat or "modern business"
        logo_prompt = (
            f"Create a striking {style} brand emblem for {name} inspired by {domain.lower()}, "
            f"combining a custom iconic symbol with a refined stylized '{initial}' monogram, crisp golden-ratio geometry, "
            f"and balanced modern typography on a clean studio backdrop."
        )

    if len(logo_prompt) > 360:
        logo_prompt = logo_prompt[:356].rsplit(" ", 1)[0].rstrip(",.; ") + "."

    return {
        "success": True,
        "message": "AI logo visual prompt generated successfully",
        "data": {"prompt": logo_prompt},
    }


@router.post("/generate-logo", operation_id="brand_generate_logo")
async def generate_ai_logo(
    request: AILogoGenerateRequest,
    current_user: CurrentUser = Depends(require_businessman),
    db=Depends(get_database)
):
    """
    Generates a professional business logo using AI, downloads and saves the asset
    directly to local storage (/uploads/brand/), and returns the verified asset reference.
    """
    owner_id = str(current_user["id"])
    await CreditService.check_credits(db, owner_id, "ai_image")
    result = await generate_and_save_ai_logo(db, owner_id, request)
    if result.get("logo_url"):
        await CreditService.deduct_credits(db, owner_id, "ai_image")
    return {
        "success": True,
        "message": "AI Logo generated successfully",
        "data": result
    }


@router.post("/dismiss", operation_id="brand_dismiss_modal")
async def dismiss_brand_kit_modal(
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database)
):
    """
    Dismisses or skips the automatic Brand Kit popup without marking it completed.
    """
    from datetime import datetime, timezone
    owner_id = str(current_user["id"])
    now = datetime.now(timezone.utc)
    
    await db["businesses"].update_one(
        {"owner_id": owner_id},
        {"$set": {"brand_kit_dismissed": True, "brand_kit_dismissed_at": now, "updated_at": now}},
        upsert=True
    )
    await db["brand_kits"].update_one(
        {"owner_id": owner_id},
        {"$set": {"brand_kit_dismissed": True, "updated_at": now}},
        upsert=True
    )
    return {
        "success": True,
        "message": "Brand Kit modal dismissed",
        "should_show_modal": False
    }


@router.get("/autofill", operation_id="brand_get_autofill")
async def get_brand_autofill(
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database)
):
    """
    Retrieves available business data from Google Maps onboarding, Website analysis,
    and business records to autofill the Brand Kit.
    Missing fields are returned as null so the frontend can distinguish available data.
    """
    owner_id = str(current_user["id"])
    autofill_data = await get_brand_kit_autofill_data(db, owner_id)
    return {
        "success": True,
        "message": "Brand Kit autofill data fetched successfully",
        "data": autofill_data
    }


@router.post("/autofill", operation_id="brand_apply_autofill")
async def apply_brand_autofill(
    current_user: CurrentUser = Depends(require_businessman),
    db=Depends(get_database)
):
    """
    Applies available autofill data into the user's persistent Brand Kit draft.
    Preserves any existing user-edited values.
    """
    owner_id = str(current_user["id"])
    autofill_data = await get_brand_kit_autofill_data(db, owner_id)
    brand = await save_brand_kit_submission(db, owner_id, autofill_data, is_draft=True, is_complete_action=False)
    return {
        "success": True,
        "message": "Brand Kit autofill data applied successfully",
        "data": brand,
        "brand_kit": brand
    }


@router.post("/analyze-website", operation_id="brand_analyze_website")
async def analyze_website_for_brand_kit(
    request: WebsiteAnalysisRequest,
    current_user: CurrentUser = Depends(require_businessman),
    db=Depends(get_database)
):
    """
    Crawls and analyzes a user-provided website URL directly from the Brand Kit flow.
    Extracts business details, metadata, authentic logo, and CSS colors,
    persisting results to Brand Kit and returning compatible schema for immediate form auto-fill.
    """
    owner_id = str(current_user["id"])
    target_url = request.get_url()
    if not target_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Website URL is required."
        )

    result = await WebsiteAnalysisService.analyze_website_direct(
        db=db,
        url=target_url,
        user_id=owner_id,
        primary_goal=request.primary_goal,
        target_audience=request.target_audience
    )

    return {
        "success": True,
        "message": "Website analysis completed successfully for Brand Kit",
        "data": result
    }


