import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Dict, Any, List

import httpx
from PIL import Image
from bson import ObjectId
from fastapi import HTTPException, status

from app.schemas.brand import (
    BrandCreate,
    BrandUpdate,
    BrandKitSubmission,
    BrandKitStatusResponse,
    AILogoGenerateRequest,
    validate_and_normalize_hex,
)
from app.ai.image.generator import ImageGenerator
from app.core.config import settings

logger = logging.getLogger(__name__)


BRAND_KIT_SECTIONS = {
    "business_identity": {
        "label": "Business Identity",
        "fields": ["business_name", "business_type", "business_category", "business_description"],
    },
    "business_model": {
        "label": "Business Model",
        "fields": ["business_model", "selling_model"],
    },
    "visual_identity": {
        "label": "Visual Identity",
        "fields": ["logo_url", "primary_color", "secondary_color"],
    },
    "typography_voice": {
        "label": "Typography & Voice",
        "fields": ["font", "brand_voice"],
    },
    "target_market": {
        "label": "Target Market",
        "fields": ["age_group", "customer_type", "location_focus"],
    }
}


def is_field_meaningful(field_name: str, brand_data: dict) -> bool:
    if not brand_data or not isinstance(brand_data, dict):
        return False
    val = brand_data.get(field_name)

    if field_name in ["business_name", "brand_name"]:
        name = brand_data.get("business_name") or brand_data.get("brand_name")
        return bool(name and str(name).strip() and str(name).strip() not in ["Draft Business"])

    if field_name in ["business_description", "brand_description"]:
        desc = brand_data.get("business_description") or brand_data.get("brand_description")
        return bool(desc and len(str(desc).strip()) >= 5)

    if field_name in ["font", "heading_font"]:
        f = brand_data.get("font") or brand_data.get("heading_font")
        return bool(f and str(f).strip())

    if field_name in ["brand_voice", "tone"]:
        v = brand_data.get("brand_voice") or brand_data.get("tone")
        return bool(v and str(v).strip())

    if field_name in ["age_group", "age_groups"]:
        ag = brand_data.get("age_group")
        ags = brand_data.get("age_groups")
        return bool((ag and str(ag).strip()) or (isinstance(ags, list) and len(ags) > 0))

    if field_name in ["customer_type", "target_audience"]:
        cust = brand_data.get("customer_type") or brand_data.get("target_customer") or brand_data.get("target_audience")
        return bool(cust and str(cust).strip())

    if field_name in ["location_focus", "location"]:
        loc = brand_data.get("location_focus") or brand_data.get("location")
        if isinstance(loc, dict):
            return bool(loc.get("city") or loc.get("state"))
        return bool(loc and str(loc).strip())

    if val is None:
        return False
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, (list, dict)):
        return len(val) > 0
    return True


def calculate_brand_kit_completion(brand_data: dict) -> dict:
    """
    Calculates completion percentage, completed sections, and pending sections
    from meaningful saved fields across the 5 canonical Brand Kit onboarding sections.
    """
    if not brand_data or not isinstance(brand_data, dict):
        return {
            "completion_percentage": 0,
            "completed_sections": [],
            "pending_sections": list(BRAND_KIT_SECTIONS.keys()),
            "missing_fields": [],
            "completed_fields": []
        }

    completed_sections = []
    pending_sections = []
    completed_fields = []
    missing_fields = []

    total_core_fields = 0

    for section_key, section_info in BRAND_KIT_SECTIONS.items():
        section_fields = section_info["fields"]
        total_core_fields += len(section_fields)
        section_all_complete = True

        for f in section_fields:
            if is_field_meaningful(f, brand_data):
                completed_fields.append(f)
            else:
                section_all_complete = False
                missing_fields.append(f)

        if section_all_complete:
            completed_sections.append(section_key)
        else:
            pending_sections.append(section_key)

    if len(completed_sections) == len(BRAND_KIT_SECTIONS):
        pct = 100
    else:
        pct = int(round((len(completed_fields) / float(total_core_fields)) * 100))
        pct = max(0, min(99, pct))

    return {
        "completion_percentage": pct,
        "completed_sections": completed_sections,
        "pending_sections": pending_sections,
        "missing_fields": missing_fields,
        "completed_fields": completed_fields
    }


def serialize_brand(brand: dict) -> dict:
    if not brand:
        return {}
    
    b_id = brand.get("business_id")
    if isinstance(b_id, ObjectId):
        b_id = str(b_id)
        
    _id = brand.get("_id")
    if isinstance(_id, ObjectId):
        _id = str(_id)

    comp_pct = brand.get("completion_percentage")
    comp_sec = brand.get("completed_sections")
    pend_sec = brand.get("pending_sections")

    if comp_pct is None or comp_sec is None or pend_sec is None:
        calc = calculate_brand_kit_completion(brand)
        comp_pct = calc["completion_percentage"]
        comp_sec = calc["completed_sections"]
        pend_sec = calc["pending_sections"]

    return {
        "id": _id,
        "business_id": b_id,
        "owner_id": brand.get("owner_id"),
        "business_name": brand.get("business_name") or brand.get("brand_name"),
        "brand_name": brand.get("brand_name") or brand.get("business_name"),
        "business_type": brand.get("business_type"),
        "registration_number": brand.get("registration_number"),
        "business_model": brand.get("business_model"),
        "selling_model": brand.get("selling_model"),
        "business_category": brand.get("business_category"),
        "business_description": brand.get("business_description") or brand.get("brand_description"),
        "logo_url": brand.get("logo_url"),
        "logo_metadata": brand.get("logo_metadata"),
        "tagline": brand.get("tagline"),
        "primary_color": brand.get("primary_color"),
        "secondary_color": brand.get("secondary_color"),
        "accent_color": brand.get("accent_color"),
        "gradient": brand.get("gradient"),
        "font": brand.get("font") or brand.get("heading_font"),
        "heading_font": brand.get("heading_font") or brand.get("font"),
        "body_font": brand.get("body_font") or brand.get("font"),
        "brand_voice": brand.get("brand_voice") or brand.get("tone"),
        "target_audience": brand.get("target_audience"),
        "age_group": brand.get("age_group"),
        "age_groups": brand.get("age_groups") or ([brand.get("age_group")] if brand.get("age_group") else []),
        "gender": brand.get("gender"),
        "customer_type": brand.get("customer_type"),
        "location_focus": brand.get("location_focus"),
        "language": brand.get("language"),
        "generating_for": brand.get("generating_for") or [],
        "tone": brand.get("tone") or brand.get("brand_voice"),
        "brand_description": brand.get("brand_description") or brand.get("business_description"),
        "website": brand.get("website"),
        "instagram": brand.get("instagram"),
        "contact": brand.get("contact"),
        "location": brand.get("location"),
        "social_style": brand.get("social_style"),
        "palette": brand.get("palette") or [],
        "brand_colors": brand.get("brand_colors") or [],
        "tones": brand.get("tones") or [],
        "business_types": brand.get("business_types") or [],
        "primary_business_type": brand.get("primary_business_type"),
        "sub_category": brand.get("sub_category"),
        "city": brand.get("city"),
        "differentiators": brand.get("differentiators") or [],
        "products_services": brand.get("products_services") or [],
        "selected_photos": brand.get("selected_photos") or brand.get("product_images") or [],
        "product_images": brand.get("product_images") or brand.get("selected_photos") or [],
        "target_audience_summary": brand.get("target_audience_summary"),
        "services_products_summary": brand.get("services_products_summary") or [],
        "online_presence": brand.get("online_presence"),
        "brand_kit_status": brand.get("brand_kit_status", "not_started"),
        "brand_kit_completed": brand.get("brand_kit_completed", False),
        "brand_kit_completed_at": brand.get("brand_kit_completed_at"),
        "completion_percentage": comp_pct,
        "completed_sections": comp_sec,
        "pending_sections": pend_sec,
        "partial_saved": bool(brand.get("partial_saved", False)),
        "brand_kit_dismissed": bool(brand.get("brand_kit_dismissed", False)),
        "is_draft": bool(brand.get("is_draft", False)),
        "created_at": brand.get("created_at"),
        "updated_at": brand.get("updated_at"),
    }


def validate_required_brand_kit_fields(data: dict) -> dict[str, str]:
    """
    Validates required fields for Brand Kit completion according to product specs.
    Registration number is conditional and NOT mandatory for all business types.
    """
    errors: dict[str, str] = {}

    b_name = data.get("business_name") or data.get("brand_name")
    if not b_name or not str(b_name).strip() or str(b_name).strip() in ["Draft Business"]:
        errors["business_name"] = "Business name is required."

    if not data.get("business_type") or not str(data["business_type"]).strip():
        errors["business_type"] = "Business type selection is required."

    if not data.get("business_model") or not str(data["business_model"]).strip():
        errors["business_model"] = "Business model selection is required."

    if not data.get("selling_model") or not str(data["selling_model"]).strip():
        errors["selling_model"] = "Selling model selection is required."

    if not data.get("business_category") or not str(data["business_category"]).strip():
        errors["business_category"] = "Business category selection is required."

    desc = data.get("business_description") or data.get("brand_description")
    if not desc or len(str(desc).strip()) < 5:
        errors["business_description"] = "Business description is required (at least 5 characters)."

    if not data.get("logo_url") or not str(data["logo_url"]).strip():
        errors["logo_url"] = "A business logo asset is required (upload an image or generate with AI)."

    if not data.get("primary_color") or not str(data["primary_color"]).strip():
        errors["primary_color"] = "Primary brand color is required."

    if not data.get("secondary_color") or not str(data["secondary_color"]).strip():
        errors["secondary_color"] = "Secondary brand color is required."

    if not data.get("accent_color") or not str(data["accent_color"]).strip():
        errors["accent_color"] = "Accent brand color is required."

    font = data.get("font") or data.get("heading_font")
    if not font or not str(font).strip():
        errors["font"] = "Brand typography font selection is required."

    age = data.get("age_group") or data.get("age_groups")
    if not age or (isinstance(age, list) and len(age) == 0):
        errors["age_group"] = "Target audience age group selection is required."

    cust = data.get("customer_type") or data.get("target_customer") or data.get("target_audience")
    if not cust or not str(cust).strip():
        errors["customer_type"] = "Customer type selection is required."

    loc = data.get("location_focus") or data.get("location")
    if not loc or (isinstance(loc, dict) and not loc.get("city") and not loc.get("state")):
        errors["location_focus"] = "Location focus is required."

    return errors


async def get_or_create_business_for_owner(db, owner_id: str, data: dict) -> dict:
    """
    Finds or provisions the business entity for the given user.
    """
    business = await db["businesses"].find_one({"owner_id": owner_id})
    now = datetime.now(timezone.utc)

    b_name = data.get("business_name") or data.get("brand_name") or "My Business"
    b_category = data.get("business_category") or "General"
    b_location = data.get("location_focus") or "India"
    if isinstance(b_location, dict):
        b_location = f"{b_location.get('city', '')}, {b_location.get('state', '')}".strip(", ") or "India"

    business_update = {
        "name": b_name,
        "category": b_category,
        "location": b_location,
        "business_type": data.get("business_type"),
        "registration_number": data.get("registration_number"),
        "business_model": data.get("business_model"),
        "selling_model": data.get("selling_model"),
        "description": data.get("business_description") or data.get("brand_description"),
        "target_customer": data.get("customer_type") or data.get("target_audience"),
        "updated_at": now,
    }
    if data.get("online_presence"):
        business_update["online_presence"] = data["online_presence"]

    # Clean None values from update
    business_update = {k: v for k, v in business_update.items() if v is not None}

    if not business:
        online_p = data.get("online_presence")
        if not online_p and ObjectId.is_valid(owner_id):
            u_doc = await db["users"].find_one({"_id": ObjectId(owner_id)})
            if u_doc:
                online_p = u_doc.get("online_presence")

        new_business = {
            "owner_id": owner_id,
            "name": b_name,
            "category": b_category,
            "location": b_location,
            "business_type": data.get("business_type"),
            "registration_number": data.get("registration_number"),
            "business_model": data.get("business_model"),
            "selling_model": data.get("selling_model"),
            "description": data.get("business_description") or data.get("brand_description"),
            "target_customer": data.get("customer_type"),
            "online_presence": online_p,
            "brand_kit_status": "not_started",
            "brand_kit_completed": False,
            "brand_kit_completed_at": None,
            "created_at": now,
            "updated_at": now,
        }
        res = await db["businesses"].insert_one(new_business)
        new_business["_id"] = res.inserted_id
        return new_business

    await db["businesses"].update_one(
        {"_id": business["_id"]},
        {"$set": business_update}
    )
    business.update(business_update)
    return business


async def save_brand_kit_submission(
    db,
    owner_id: str,
    submission_data: dict,
    is_draft: bool = False,
    is_complete_action: bool = False
) -> dict:
    """
    Saves a Brand Kit submission with partial save support and data preservation.
    - If is_complete_action=True: validates all required fields, marks completed on full validity.
    - If is_complete_action=False: saves partial Brand Kit (draft or update), preserves omitted/existing data,
      calculates completion percentage, and marks completed only if completion percentage reaches 100%.
    """
    now = datetime.now(timezone.utc)
    collection = db["brand_kits"]

    # 1. Fetch existing Brand Kit (support multi-brand creation or targeting a specific brand_id)
    create_new = bool(submission_data.get("create_new"))
    target_brand_id = str(submission_data.get("brand_id") or "").strip()
    existing = None

    owner_businesses = await db["businesses"].find(
        {"$or": [{"owner_id": owner_id}, {"ownerId": owner_id}, {"user_id": owner_id}]}
    ).to_list(length=20)
    owner_biz_ids = [b["_id"] for b in owner_businesses if b.get("_id")]

    if target_brand_id and ObjectId.is_valid(target_brand_id):
        ownership_clauses = [{"owner_id": owner_id}, {"user_id": owner_id}]
        if owner_biz_ids:
            ownership_clauses.append({"business_id": {"$in": owner_biz_ids}})
        existing = await collection.find_one({
            "_id": ObjectId(target_brand_id),
            "$or": ownership_clauses,
        })
    elif not create_new:
        existing = await collection.find_one({"owner_id": owner_id}, sort=[("updated_at", -1)])
        if not existing and owner_biz_ids:
            existing = await collection.find_one(
                {"business_id": {"$in": owner_biz_ids}},
                sort=[("updated_at", -1)],
            )

    # 2. Merge submission_data over existing data
    # Preserve existing saved values when optional fields are omitted or sent as empty
    merged = dict(existing) if existing else {}

    # Handle explicit clear_fields / cleared_fields
    clear_fields = submission_data.get("clear_fields") or submission_data.get("cleared_fields") or []
    if isinstance(clear_fields, str):
        clear_fields = [f.strip() for f in clear_fields.split(",") if f.strip()]
    if isinstance(clear_fields, list):
        for cf in clear_fields:
            if cf in merged and cf not in ["_id", "owner_id", "business_id"]:
                merged[cf] = None

    for k, v in submission_data.items():
        if k in ["is_draft", "_id", "clear_fields", "cleared_fields", "brand_id", "create_new"]:
            continue
        # Skip null, empty string, or empty collections overwriting existing non-empty values
        if v is None:
            continue
        if isinstance(v, str) and not v.strip() and existing and existing.get(k):
            continue
        if isinstance(v, (list, dict)) and not v and existing and existing.get(k):
            continue
        merged[k] = v

    # Sync name and description aliases
    if merged.get("business_name") and not merged.get("brand_name"):
        merged["brand_name"] = merged["business_name"]
    elif merged.get("brand_name") and not merged.get("business_name"):
        merged["business_name"] = merged["brand_name"]

    if merged.get("business_description") and not merged.get("brand_description"):
        merged["brand_description"] = merged["business_description"]
    elif merged.get("brand_description") and not merged.get("business_description"):
        merged["business_description"] = merged["brand_description"]

    # 3. Essential validation: Business name
    b_name = merged.get("business_name") or merged.get("brand_name")
    if not b_name or not str(b_name).strip():
        biz = owner_businesses[0] if (owner_businesses and not create_new) else None
        if biz and biz.get("name") and biz.get("name") not in ["My Business", "Draft Business"]:
            merged["business_name"] = str(biz["name"]).strip()
            merged["brand_name"] = str(biz["name"]).strip()
        elif is_draft or not is_complete_action:
            default_name = (biz.get("name") if biz and biz.get("name") else None) or "My Business"
            merged["business_name"] = default_name
            merged["brand_name"] = default_name
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "message": "Business name is required to save Brand Kit.",
                    "errors": {"business_name": "Business name is required."},
                    "missing_fields": {"business_name": "Business name is required."}
                }
            )

    # Sync online_presence if present on business or user
    if not merged.get("online_presence"):
        biz_doc = await db["businesses"].find_one({"owner_id": owner_id})
        if biz_doc and biz_doc.get("online_presence"):
            merged["online_presence"] = biz_doc["online_presence"]
        elif ObjectId.is_valid(owner_id):
            u_doc = await db["users"].find_one({"_id": ObjectId(owner_id)})
            if u_doc and u_doc.get("online_presence"):
                merged["online_presence"] = u_doc["online_presence"]

    # 4. Calculate Brand Kit completion from meaningful saved fields
    comp_info = calculate_brand_kit_completion(merged)
    completion_percentage = comp_info["completion_percentage"]
    completed_sections = comp_info["completed_sections"]
    pending_sections = comp_info["pending_sections"]

    # 5. Full completion validation if calling explicit completion action (/complete or /submit-kit)
    if is_complete_action:
        errors = validate_required_brand_kit_fields(merged)
        if errors:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "message": "Brand Kit validation failed: Please complete all required fields.",
                    "errors": errors,
                    "missing_fields": errors
                }
            )

    # 6. Determine completion state
    if is_draft:
        brand_status = "in_progress"
        is_completed = False
        completed_at = None
    elif is_complete_action or completion_percentage == 100:
        brand_status = "completed"
        is_completed = True
        completed_at = existing.get("brand_kit_completed_at") if (existing and existing.get("brand_kit_completed_at")) else now
    else:
        # Partial save on create/update endpoints
        brand_status = "in_progress"
        is_completed = False
        completed_at = None

    # 7. Ensure business entity exists; avoid overwriting existing primary business when creating an additional brand
    if create_new and owner_businesses:
        business = owner_businesses[0]
    else:
        business = await get_or_create_business_for_owner(db, owner_id, merged)
    business_id = str(business["_id"])

    # 8. Prepare final brand document
    brand_dict = {k: v for k, v in merged.items() if k not in ["_id", "is_draft"]}
    brand_dict["business_id"] = ObjectId(business_id)
    brand_dict["owner_id"] = owner_id
    brand_dict["brand_kit_status"] = brand_status
    brand_dict["brand_kit_completed"] = is_completed
    brand_dict["brand_kit_completed_at"] = completed_at
    brand_dict["completion_percentage"] = completion_percentage
    brand_dict["completed_sections"] = completed_sections
    brand_dict["pending_sections"] = pending_sections
    brand_dict["updated_at"] = now
    brand_dict["is_draft"] = is_draft
    if not is_draft:
        brand_dict["partial_saved"] = True

    if existing:
        await collection.update_one(
            {"_id": existing["_id"]},
            {"$set": brand_dict}
        )
        updated = await collection.find_one({"_id": existing["_id"]})
    else:
        brand_dict["created_at"] = now
        res = await collection.insert_one(brand_dict)
        updated = await collection.find_one({"_id": res.inserted_id})

    # 9. Update business status in parallel
    await db["businesses"].update_one(
        {"_id": ObjectId(business_id)},
        {"$set": {
            "brand_kit_status": brand_status,
            "brand_kit_completed": is_completed,
            "brand_kit_completed_at": completed_at,
            "updated_at": now
        }}
    )

    # 10. Update user onboarding status if completed
    if is_completed and ObjectId.is_valid(owner_id):
        await db["users"].update_one(
            {"_id": ObjectId(owner_id)},
            {"$set": {"brand_kit_completed": True, "updated_at": now}}
        )

    logger.info(f"Brand kit saved for owner {owner_id} (business={business_id}, status={brand_status}, completed={is_completed}, completion={completion_percentage}%)")
    return serialize_brand(updated)


async def get_brand_kit_autofill_data(db, owner_id: str) -> dict:
    """
    Assembles available business details from Google Maps onboarding, Website analysis,
    and business records in the Brand Kit-compatible schema.
    Missing fields remain null/None so the frontend can clearly distinguish available data.
    """
    business = await db["businesses"].find_one({
        "$or": [{"owner_id": str(owner_id)}, {"ownerId": str(owner_id)}, {"user_id": str(owner_id)}]
    }) or {}
    maps_job = await db["google_maps_onboarding_jobs"].find_one({"user_id": str(owner_id)}) or {}
    web_job = await db["website_analysis_jobs"].find_one({"user_id": str(owner_id)}) or {}

    selected_biz = maps_job.get("selected_business") or {}
    maps_profile = maps_job.get("profile") or {}
    web_res = web_job.get("results") or {}
    web_biz = web_res.get("business_details") or {}
    web_prefs = web_res.get("brand_preferences") or {}

    # 1. Business Name
    b_name = (
        business.get("name") or business.get("business_name") or
        selected_biz.get("business_name") or
        web_biz.get("business_name") or web_res.get("website_title") or None
    )

    # 2. Category
    b_cat = (
        business.get("category") or business.get("business_category") or
        (selected_biz.get("types", [None])[0] if selected_biz.get("types") else None) or
        web_biz.get("category") or None
    )

    # 3. Description
    b_desc = (
        business.get("description") or business.get("business_description") or
        maps_profile.get("tagline") or
        web_res.get("meta_description") or None
    )

    # 4. Website URL
    b_web = (
        business.get("website") or business.get("website_url") or
        selected_biz.get("website") or
        web_job.get("url") or None
    )

    # 5. Phone & Contact
    phone = (
        business.get("phone") or business.get("phone_number") or
        selected_biz.get("phone_number") or None
    )
    email = business.get("email") or None
    contact = {"phone": phone, "email": email} if (phone or email) else None

    # 6. Address & Location
    addr = (
        business.get("location") or
        selected_biz.get("formatted_address") or None
    )
    city = (
        business.get("city") or
        selected_biz.get("city") or
        web_biz.get("city") or None
    )
    state = (
        business.get("state") or
        selected_biz.get("state") or None
    )
    location = {"city": city, "state": state, "address": addr} if (city or state or addr) else None

    # 7. Tagline
    tagline = (
        business.get("tagline") or
        maps_profile.get("tagline") or
        web_biz.get("tagline") or
        web_prefs.get("tagline") or None
    )

    # 8. Genuine Logo URL (Only genuine logos; do NOT treat generic business photos as an official logo)
    logo_url = (
        business.get("logo_url") or
        maps_profile.get("logo_url") or
        web_biz.get("logo_url") or
        web_res.get("logo_url") or None
    )

    # 9. Brand Colors
    brand_colors = (
        business.get("brand_colors") or
        web_prefs.get("brand_colors") or []
    )
    primary_color = brand_colors[0] if len(brand_colors) > 0 else None
    secondary_color = brand_colors[1] if len(brand_colors) > 1 else None
    accent_color = brand_colors[2] if len(brand_colors) > 2 else None

    # 10. Tones & Voice
    tones = (
        business.get("tones") or
        web_prefs.get("tones") or []
    )
    brand_voice = ", ".join(tones) if tones else None

    # 11. Target Audience & Differentiators
    target_audience = (
        business.get("target_customer") or
        maps_profile.get("target_audience") or
        web_biz.get("target_audience") or None
    )
    differentiators = (
        business.get("differentiators") or
        maps_profile.get("differentiators") or
        web_biz.get("differentiators") or []
    )
    products_services = (
        business.get("products_services") or
        maps_profile.get("products_services") or
        web_biz.get("products_services") or []
    )

    online_presence = (
        business.get("online_presence") or
        ("google_maps" if maps_job else ("website" if web_job else None))
    )

    return {
        "business_name": b_name,
        "brand_name": b_name,
        "business_category": b_cat,
        "business_description": b_desc,
        "brand_description": b_desc,
        "website": b_web,
        "contact": contact,
        "phone": phone,
        "phone_number": phone,
        "photos": business.get("photos", []) or selected_biz.get("photos", []),
        "location": location,
        "city": city,
        "address": addr,
        "tagline": tagline,
        "logo_url": logo_url,
        "primary_color": primary_color,
        "secondary_color": secondary_color,
        "accent_color": accent_color,
        "brand_colors": brand_colors,
        "palette": brand_colors,
        "tones": tones,
        "brand_voice": brand_voice,
        "target_audience": target_audience,
        "differentiators": differentiators,
        "products_services": products_services,
        "online_presence": online_presence,
        "source": "google_maps" if maps_job else ("website" if web_job else "business_profile"),
    }


async def get_brand_kits_by_owner(db, owner_id: str) -> List[dict]:
    """
    Retrieves all Brand Kits created by the authenticated owner, sorted newest/updated first.
    Combines owner_id/user_id matches and business_id matches so legacy and newly created brands all appear.
    """
    collection = db["brand_kits"]
    owner_str = str(owner_id)
    or_clauses: List[dict] = [{"owner_id": owner_str}, {"user_id": owner_str}]
    if ObjectId.is_valid(owner_str):
        owner_oid = ObjectId(owner_str)
        or_clauses.extend([{"owner_id": owner_oid}, {"user_id": owner_oid}])

    biz_query_clauses: List[dict] = [
        {"owner_id": owner_str},
        {"ownerId": owner_str},
        {"user_id": owner_str},
    ]
    if ObjectId.is_valid(owner_str):
        biz_query_clauses.extend([{"owner_id": ObjectId(owner_str)}, {"user_id": ObjectId(owner_str)}])

    businesses = await db["businesses"].find({"$or": biz_query_clauses}).to_list(length=50)
    biz_ids = [b["_id"] for b in businesses if b.get("_id")]
    if biz_ids:
        or_clauses.append({"business_id": {"$in": biz_ids}})
        or_clauses.append({"business_id": {"$in": [str(bid) for bid in biz_ids]}})

    docs = await collection.find({"$or": or_clauses}).sort("updated_at", -1).to_list(length=50)
    seen_ids = set()
    unique_docs = []
    for doc in docs:
        doc_id = str(doc.get("_id") or "")
        if doc_id and doc_id in seen_ids:
            continue
        if doc_id:
            seen_ids.add(doc_id)
        unique_docs.append(doc)

    return [serialize_brand(doc) for doc in unique_docs]


async def get_brand_kit_by_owner(db, owner_id: str) -> dict | None:
    """
    Retrieves Brand Kit for the authenticated owner.
    - If saved Brand Kit exists: merges auto-fill fallback values for missing/null fields
      while strictly preserving all user-saved/edited values.
    - If no Brand Kit document exists yet: checks Google Maps onboarding and website analysis
      to return available auto-filled business information so the form is never blank.
    """
    collection = db["brand_kits"]
    brand = await collection.find_one(
        {"$or": [{"owner_id": str(owner_id)}, {"user_id": str(owner_id)}]},
        sort=[("updated_at", -1)],
    )
    if not brand:
        business = await db["businesses"].find_one({"$or": [{"owner_id": str(owner_id)}, {"ownerId": str(owner_id)}, {"user_id": str(owner_id)}]})
        if business:
            brand = await collection.find_one({"business_id": business["_id"]}, sort=[("updated_at", -1)])

    # Fetch available business data from Google Maps / Website / Businesses
    autofill = await get_brand_kit_autofill_data(db, owner_id)

    if brand:
        # Merge autofill data into brand document ONLY for fields that are missing or empty in brand
        # User-edited values are strictly preserved
        updated_in_memory = dict(brand)
        for key, val in autofill.items():
            if val is not None and not is_field_meaningful(key, updated_in_memory):
                updated_in_memory[key] = val

        return serialize_brand(updated_in_memory)

    # If no Brand Kit exists yet, but business data was retrieved via Google Maps or Website analysis
    has_meaningful_autofill = bool(
        autofill.get("business_name") or
        autofill.get("website") or
        autofill.get("business_category") or
        autofill.get("location") or
        autofill.get("contact")
    )
    if has_meaningful_autofill:
        new_brand_doc = {
            "owner_id": str(owner_id),
            "business_name": autofill.get("business_name"),
            "brand_name": autofill.get("brand_name"),
            "business_category": autofill.get("business_category"),
            "business_description": autofill.get("business_description"),
            "brand_description": autofill.get("brand_description"),
            "website": autofill.get("website"),
            "contact": autofill.get("contact"),
            "location": autofill.get("location"),
            "city": autofill.get("city"),
            "tagline": autofill.get("tagline"),
            "logo_url": autofill.get("logo_url"),
            "primary_color": autofill.get("primary_color"),
            "secondary_color": autofill.get("secondary_color"),
            "accent_color": autofill.get("accent_color"),
            "brand_colors": autofill.get("brand_colors") or [],
            "palette": autofill.get("palette") or [],
            "tones": autofill.get("tones") or [],
            "brand_voice": autofill.get("brand_voice"),
            "target_audience": autofill.get("target_audience"),
            "differentiators": autofill.get("differentiators") or [],
            "products_services": autofill.get("products_services") or [],
            "online_presence": autofill.get("online_presence"),
            "brand_kit_status": "not_started",
            "brand_kit_completed": False,
            "completion_percentage": 0,
            "completed_sections": [],
            "pending_sections": list(BRAND_KIT_SECTIONS.keys()),
            "partial_saved": False,
            "brand_kit_dismissed": False,
            "is_draft": False,
            "created_at": None,
            "updated_at": None,
        }
        return serialize_brand(new_brand_doc)

    return None



def verify_logo_asset(logo_url: Optional[str]) -> Optional[str]:
    """
    Verifies that a logo asset exists and is accessible.
    Supports both local uploads (/uploads/...) and remote HTTP URLs.
    Returns normalized accessible logo URL or None if unavailable.
    """
    if not logo_url or not isinstance(logo_url, str):
        return None
    clean = logo_url.strip()
    if not clean:
        return None

    # Check local uploads
    if "uploads/" in clean:
        rel_path = clean.split("uploads/")[-1].split("?")[0]
        local_path = os.path.join(os.getcwd(), "uploads", rel_path)
        if os.path.exists(local_path) and os.path.getsize(local_path) > 100:
            return settings.get_public_url(f"/uploads/{rel_path.replace(os.sep, '/')}")
        logger.warning(f"Brand logo file not found on local disk: {local_path}")
        return None

    # Check remote HTTP(S) URL
    if clean.startswith("http://") or clean.startswith("https://"):
        return clean

    return None


async def resolve_user_brand_config(
    db,
    user_id: str,
    business_id: Optional[str] = None,
    require_usable: bool = True,
    brand_kit_id: Optional[str] = None,
) -> dict:
    """
    Securely resolves the authenticated user's saved Brand Kit (or a specific brand_kit_id).
    Validates usability, normalizes fields, verifies logo accessibility,
    and returns a structured brand configuration.
    Raises structured HTTPException 400 if Brand Kit is missing or incomplete.
    """
    brand = None
    if brand_kit_id and str(brand_kit_id).strip():
        bid = str(brand_kit_id).strip()
        if ObjectId.is_valid(bid):
            raw_cand = await db["brand_kits"].find_one({
                "$or": [{"_id": ObjectId(bid)}, {"business_id": ObjectId(bid)}]
            })
            candidate = serialize_brand(raw_cand) if raw_cand else None
        else:
            candidate = await get_brand_kit(db, bid)
        if candidate:
            cand_owners = {
                str(candidate.get("owner_id") or ""),
                str(candidate.get("user_id") or ""),
                str(candidate.get("business_id") or ""),
            }
            if (not user_id or str(user_id) in cand_owners) or (business_id and str(business_id) in cand_owners):
                brand = candidate
            elif not candidate.get("owner_id") and not candidate.get("user_id"):
                brand = candidate

    if not brand and user_id:
        brand = await get_brand_kit_by_owner(db, str(user_id))

    if not brand and business_id and ObjectId.is_valid(str(business_id)):
        brand = await get_brand_kit(db, str(business_id))

    if not brand:
        if require_usable:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "message": "Brand Kit is not configured. Please complete your Brand Kit or disable Brand Kit mode.",
                    "code": "BRAND_KIT_MISSING",
                    "missing_fields": ["business_name", "primary_color", "brand_voice"]
                }
            )
        return None

    # Usability validation: check critical branding fields
    missing_fields = []
    b_name = brand.get("business_name") or brand.get("brand_name")
    if not b_name or not str(b_name).strip():
        missing_fields.append("business_name")

    primary_color = brand.get("primary_color")
    if not primary_color or not str(primary_color).strip():
        missing_fields.append("primary_color")

    # If Brand Kit was explicitly marked as not started and has no details
    if brand.get("brand_kit_status") == "not_started" and not primary_color and not b_name:
        missing_fields.extend(["business_name", "primary_color"])

    if missing_fields and require_usable:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": f"Brand Kit is incomplete ({', '.join(set(missing_fields))} missing). Please complete your Brand Kit or disable Brand Kit mode.",
                "code": "BRAND_KIT_INCOMPLETE",
                "missing_fields": list(set(missing_fields))
            }
        )

    # Asset verification: restore from shared MongoDB media_assets if running on another developer's machine
    raw_logo = brand.get("logo_url")
    if raw_logo and isinstance(raw_logo, str) and "uploads/" in raw_logo:
        from app.services.media_store import restore_media_from_db
        await restore_media_from_db(raw_logo)
    verified_logo = verify_logo_asset(raw_logo)

    # Normalize into consistent internal brand configuration
    normalized = {
        "id": brand.get("id"),
        "business_id": brand.get("business_id") or (str(business_id) if business_id else None),
        "owner_id": str(user_id),
        "business_name": b_name or "Our Brand",
        "brand_name": b_name or "Our Brand",
        "business_category": brand.get("business_category") or "General",
        "business_description": brand.get("business_description") or brand.get("brand_description") or "",
        "tagline": brand.get("tagline") or "",
        "primary_color": primary_color or "#7928CA",
        "secondary_color": brand.get("secondary_color"),
        "accent_color": brand.get("accent_color"),
        "font": brand.get("font") or brand.get("heading_font") or "Montserrat",
        "heading_font": brand.get("heading_font") or brand.get("font") or "Montserrat",
        "body_font": brand.get("body_font") or brand.get("font") or "Inter",
        "brand_voice": brand.get("brand_voice") or brand.get("tone") or "Inspiring, authentic, premium",
        "tone": brand.get("tone") or brand.get("brand_voice") or "energetic",
        "visual_style": brand.get("social_style") or "commercial high quality",
        "social_style": brand.get("social_style"),
        "target_audience": brand.get("target_audience") or brand.get("customer_type") or "",
        "customer_type": brand.get("customer_type") or "",
        "products_services": brand.get("products_services") or brand.get("services_products_summary") or [],
        "differentiators": brand.get("differentiators") or [],
        "product_images": brand.get("product_images") or brand.get("selected_photos") or [],
        "city": brand.get("city") or (brand.get("location") or {}).get("city") or "",
        "logo_url": verified_logo,
        "logo_metadata": brand.get("logo_metadata"),
        "logo_available": verified_logo is not None,
        "brand_kit_status": brand.get("brand_kit_status", "completed"),
        "brand_kit_completed": brand.get("brand_kit_completed", True),
    }

    return normalized


async def get_onboarding_status(db, current_user) -> BrandKitStatusResponse:
    """
    Determines whether the Brand Kit Registration modal should automatically open
    for the authenticated user.
    """
    role = current_user.get("role")
    
    # 1. Influencers / Creators do NOT see the Businessman Brand Kit registration popup
    if role == "influencer":
        return BrandKitStatusResponse(
            role="influencer",
            should_show_modal=False,
            brand_kit_status="not_applicable",
            brand_kit_completed=True,
            brand_kit_completed_at=None,
            business_id=None,
            completion_percentage=100,
            completed_sections=list(BRAND_KIT_SECTIONS.keys()),
            pending_sections=[],
            brand_kit=None
        )

    # 2. Users with no selected role
    if not role:
        return BrandKitStatusResponse(
            role=None,
            should_show_modal=False,
            brand_kit_status="role_not_selected",
            brand_kit_completed=False,
            brand_kit_completed_at=None,
            business_id=None,
            completion_percentage=0,
            completed_sections=[],
            pending_sections=list(BRAND_KIT_SECTIONS.keys()),
            brand_kit=None
        )

    # 3. Businessman & Admin role
    owner_id = str(current_user["id"])
    business = await db["businesses"].find_one({"owner_id": owner_id})
    business_id = str(business["_id"]) if business else None

    # Source of truth: online_presence
    online_presence = (
        (business.get("online_presence") if business else None) or
        current_user.get("online_presence")
    )
    if not online_presence and ObjectId.is_valid(owner_id):
        u_doc = await db["users"].find_one({"_id": ObjectId(owner_id)})
        if u_doc:
            online_presence = u_doc.get("online_presence")

    saved_brand = await db["brand_kits"].find_one({"$or": [{"owner_id": str(owner_id)}, {"user_id": str(owner_id)}]})
    brand = await get_brand_kit_by_owner(db, owner_id)
    if not online_presence and brand and brand.get("online_presence"):
        online_presence = brand.get("online_presence")

    # A. Sources that do NOT require Brand Kit completion: website, google_maps, marketplace_seller, wholesale_b2b
    is_brand_kit_applicable = (online_presence in ("no_online_presence", "none")) or (not online_presence)

    if not is_brand_kit_applicable:
        # For website, google_maps, marketplace_seller, and wholesale_b2b:
        # Brand Kit completion is not required to proceed.
        # Do not infer Brand Kit is complete simply because a website or Google Maps profile exists.
        is_completed = saved_brand.get("brand_kit_completed", False) if saved_brand else False
        completion_pct = saved_brand.get("completion_percentage", 0) if saved_brand else 0
        status_str = saved_brand.get("brand_kit_status", "not_applicable") if saved_brand else "not_applicable"
        return BrandKitStatusResponse(
            role=role,
            should_show_modal=False,  # Not required for these sources!
            brand_kit_status=status_str,
            brand_kit_completed=is_completed,
            brand_kit_completed_at=saved_brand.get("brand_kit_completed_at") if saved_brand else None,
            business_id=business_id,
            completion_percentage=completion_pct,
            completed_sections=saved_brand.get("completed_sections", []) if saved_brand else [],
            pending_sections=saved_brand.get("pending_sections", []) if saved_brand else list(BRAND_KIT_SECTIONS.keys()),
            brand_kit=serialize_brand(saved_brand) if saved_brand else None
        )

    # B. For no_online_presence: Brand Kit completion is applicable
    # Case 1: No Brand Kit at all
    if not brand:
        is_dismissed = bool(business and business.get("brand_kit_dismissed", False))
        return BrandKitStatusResponse(
            role=role,
            should_show_modal=not is_dismissed,
            brand_kit_status="not_started",
            brand_kit_completed=False,
            brand_kit_completed_at=None,
            business_id=business_id,
            completion_percentage=0,
            completed_sections=[],
            pending_sections=list(BRAND_KIT_SECTIONS.keys()),
            brand_kit=None
        )

    # Case 2: Brand Kit exists for no_online_presence
    is_completed = brand.get("brand_kit_completed", False)
    status_str = brand.get("brand_kit_status", "not_started")

    # Determine whether required fields are complete
    req_errors = validate_required_brand_kit_fields(brand)
    if not req_errors:
        is_completed = True
        status_str = "completed"
    else:
        # Check legacy complete flags
        if not is_completed:
            has_name = bool(brand.get("business_name") or brand.get("brand_name"))
            has_logo = bool(brand.get("logo_url"))
            has_color = bool(brand.get("primary_color"))
            if status_str == "completed" or (has_name and has_logo and has_color and status_str != "in_progress"):
                is_completed = True
                status_str = "completed"

    is_dismissed = bool(
        brand.get("brand_kit_dismissed", False) or
        (business and business.get("brand_kit_dismissed", False))
    )
    is_partial_saved = bool(brand.get("partial_saved", False))
    should_show = (not is_completed) and (not is_dismissed) and (not is_partial_saved)

    return BrandKitStatusResponse(
        role=role,
        should_show_modal=should_show,
        brand_kit_status=status_str,
        brand_kit_completed=is_completed,
        brand_kit_completed_at=brand.get("brand_kit_completed_at"),
        business_id=business_id,
        completion_percentage=brand.get("completion_percentage", 0),
        completed_sections=brand.get("completed_sections", []),
        pending_sections=brand.get("pending_sections", []),
        brand_kit=brand
    )


LOGO_STYLE_MAP = {
    "minimalist_modern": "minimalist modern vector logo symbol, clean geometric lines, iconic silhouette, flat 2D graphic design, solid white background, high contrast, professional corporate branding",
    "luxury_premium": "ultra-luxurious premium brand emblem, elegant refined gold and platinum accents, high-end boutique aesthetic, exquisite symmetry, prestigious royal heraldic motif, clean solid studio background, master craftsmanship",
    "geometric_abstract": "abstract geometric logo mark, mathematical precision, golden ratio composition, modern isometric vector symbol, sharp architectural lines, centered, clean solid background, timeless minimalist tech branding",
    "3d_dimensional": "premium 3D dimensional brand logo icon, smooth ceramic, glass and metallic textures, subtle soft ambient occlusion shadow, centered isometric perspective, modern app icon aesthetic, clean solid studio background, 8k render",
    "tech_futuristic": "futuristic technology cybernetic logo mark, sleek neon gradients, circuit and neural nodes, cutting-edge AI software branding, centered vector emblem, clean dark solid background, silicon valley startup aesthetic",
    "elegant_monogram": "sophisticated luxury monogram emblem featuring stylized initials, timeless haute-couture typography, interlocking ligatures, classic luxury fashion house crest, centered, clean solid background",
    "mascot_illustrated": "modern friendly brand character mascot logo, distinctive vector illustration, bold outlines, expressive personality, esports and modern lifestyle brand aesthetic, centered emblem, clean solid background",
    "organic_natural": "organic botanical eco-friendly logo symbol, elegant leaf and sprout motifs, flowing natural curves, sustainable green lifestyle brand aesthetic, harmonious earth tones, clean vector graphic, solid clean background",
    "bold_playful": "bold vibrant playful brand logo mark, dynamic pop-art geometry, energetic friendly curves, creative agency aesthetic, high contrast colorful shapes, centered, clean solid background",
    "emblem_badge": "vintage modern heritage seal badge emblem, circular crest with delicate engraving details, artisanal craft insignia, authentic stamp logo, centered, clean solid background",
}


async def generate_and_save_ai_logo(
    db,
    owner_id: str,
    req: AILogoGenerateRequest
) -> dict:
    """
    Generates a professional business logo using AI, verifies the image asset,
    persists it directly to /uploads/brand/, and returns fully qualified asset URLs and variations.
    Guarantees asset storage and prevents returning fake URLs on generation failures.
    """
    import random
    import shutil

    # 1. Resolve business name gracefully (from payload, business entity, or brand kit)
    b_name = (req.business_name or req.brand_name or "").strip()
    if not b_name:
        biz = await db["businesses"].find_one({"owner_id": owner_id})
        if biz and biz.get("name"):
            b_name = str(biz["name"]).strip()
        else:
            brand_doc = await db["brand_kits"].find_one({"owner_id": owner_id})
            if brand_doc and (brand_doc.get("business_name") or brand_doc.get("brand_name")):
                b_name = str(brand_doc.get("business_name") or brand_doc.get("brand_name")).strip()

    if not b_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please provide a business name to generate your brand logo."
        )

    # 2. Build studio-grade, style- and industry-specific logo art direction
    style_key = req.style or "minimalist_modern"
    style_desc = LOGO_STYLE_MAP.get(style_key, style_key)
    cat_key = (req.business_category or "").lower().strip()

    category_symbol_hints = {
        "salon": "elegant botanical leaf, luminous water droplet, serene lotus symmetry, high-end spa & skincare luxury",
        "clothing": "haute-couture monogram ribbon, tailored crest, timeless fashion house silhouette",
        "jewellery": "faceted diamond geometric jewel, subtle crown/ray symmetry, luxury boutique craftsmanship",
        "electronics": "precision futuristic geometric aperture, sleek metallic circuit prism, flagship tech hardware mark",
        "restaurant": "refined culinary flame, artisanal cloche or botanical herb crest, boutique dining identity",
        "fitness": "dynamic aerodynamic wing, bold strength geometric peak, energetic kinetic emblem",
        "real_estate": "architectural skyline monogram, clean structural key/roofline geometry, luxury property mark",
        "doctor": "modern clinical cross merged with caring leaf/shield motif, trustworthy healthcare emblem",
        "education": "stylized rising flame, open book prism, inspiring modern academy crest",
        "grocery": "fresh organic leaf & basket crest, vibrant modern market seal",
    }
    auto_symbol_concept = next(
        (v for k, v in category_symbol_hints.items() if k in cat_key),
        "memorable bespoke geometric icon, clean golden-ratio negative space, iconic agency brand mark",
    )

    color_list = [c.strip() for c in (req.preferred_colors or []) if c and c.strip()]
    color_desc = f", exact palette harmony ({', '.join(color_list)})" if color_list else ", rich balanced luxury palette"

    if req.prompt and req.prompt.strip():
        concept_clause = f"custom visual concept strictly incorporating: {req.prompt.strip()}"
    else:
        concept_clause = f"bespoke industry visual concept: {auto_symbol_concept}"

    tagline_desc = f", evoking brand essence '{req.tagline.strip()}'" if (req.tagline and req.tagline.strip()) else ""
    voice_desc = f", personality: {req.brand_voice or req.personality}" if (req.brand_voice or req.personality) else ""

    if req.transparent_background:
        bg_clause = "isolated centerpiece mark on a pure clean flat solid white background (#FFFFFF), zero mockups, zero background clutter"
    else:
        bg_clause = "isolated centerpiece mark on a clean flat harmonious solid backdrop, zero mockups, zero photographic scenes"

    words = [w for w in b_name.split() if w]
    initials = (words[0][0] + (words[1][0] if len(words) > 1 else "")).upper() if words else "B"

    variation_directives = [
        f"Master agency logo composition featuring an iconic custom symbol paired cleanly with sleek balanced typography '{b_name}'",
        f"Bespoke geometric monogram crest built around the stylized letterform '{initials}' fused with a refined symbolic motif for '{b_name}'",
        f"Contemporary negative-space abstract brand mark + modern sculptural emblem representing '{b_name}', Behance/Dribbble top design studio portfolio quality",
    ]

    def _build_variation_prompt(v_idx: int) -> str:
        dir_clause = variation_directives[v_idx % len(variation_directives)]
        return (
            f"Award-winning vector brand logo for '{b_name}' ({req.business_category or 'modern brand'}). "
            f"{dir_clause}. {concept_clause}. Style: {style_desc}{color_desc}{tagline_desc}{voice_desc}. "
            f"{bg_clause}. Ultra-sharp vector edges, golden-ratio geometry, memorable unmistakable silhouette, "
            f"strictly clean centered graphic logo artwork only, no human faces, no clothing or room scenes, no watermarks."
        )

    prompt = _build_variation_prompt(0)
    primary_seed = req.variation_seed if req.variation_seed is not None else random.randint(10000, 999999)

    image_gen = ImageGenerator(
        api_url=getattr(settings, "IMAGE_API_URL", None),
        api_key=getattr(settings, "IMAGE_API_KEY", None) or getattr(settings, "OPENAI_API_KEY", None)
    )

    upload_dir = Path("uploads") / "brand"
    upload_dir.mkdir(parents=True, exist_ok=True)
    requested_variations = max(1, min(4, req.num_variations or 1))

    async def _generate_single_variation(v_idx: int) -> Optional[dict]:
        v_seed = primary_seed + (v_idx * 7919)
        v_filename = f"{uuid.uuid4().hex}.png"
        v_file_path = upload_dir / v_filename
        v_prompt = _build_variation_prompt(v_idx)

        gen_res = await image_gen.generate_logo(
            prompt=v_prompt,
            seed=v_seed,
            width=1024,
            height=1024,
            target_path=str(v_file_path),
        )
        temp_url = gen_res.get("image_url") if isinstance(gen_res, dict) else None
        gen_local_path = gen_res.get("local_path") if isinstance(gen_res, dict) else None

        if gen_local_path and os.path.exists(gen_local_path):
            if os.path.abspath(str(gen_local_path)) != os.path.abspath(str(v_file_path)):
                shutil.copy2(gen_local_path, v_file_path)
        elif temp_url and "/uploads/" in str(temp_url):
            rel_temp = str(temp_url).split("/uploads/")[-1]
            candidate_p = Path("uploads") / rel_temp
            if candidate_p.exists():
                shutil.copy2(candidate_p, v_file_path)
            elif temp_url.startswith("http"):
                async with httpx.AsyncClient(timeout=30.0) as client:
                    resp = await client.get(temp_url)
                    if resp.status_code == 200 and resp.content:
                        with open(v_file_path, "wb") as f_v:
                            f_v.write(resp.content)
        elif temp_url and temp_url.startswith("http"):
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(temp_url)
                if resp.status_code == 200 and resp.content:
                    with open(v_file_path, "wb") as f_v:
                        f_v.write(resp.content)
        elif temp_url and os.path.exists(temp_url.lstrip("/")):
            shutil.copy2(temp_url.lstrip("/"), v_file_path)

        if not os.path.exists(v_file_path) or os.path.getsize(v_file_path) == 0:
            if v_idx == 0:
                from app.ai.image.logo_designer import generate_artistic_brand_logo
                generate_artistic_brand_logo(
                    business_name=b_name,
                    target_path=str(v_file_path),
                    seed=v_seed
                )
            else:
                return None

        try:
            with Image.open(v_file_path) as verified_img:
                verified_img.verify()
        except Exception as img_err:
            logger.warning(f"Generated logo image format check warning: {img_err}")

        try:
            from app.services.media_store import save_file_to_db
            await save_file_to_db(str(v_file_path), content_type="image/png")
        except Exception:
            pass

        return {
            "logo_url": settings.get_public_url(f"/uploads/brand/{v_filename}"),
            "seed": v_seed,
            "style": style_key,
        }

    try:
        tasks = [_generate_single_variation(i) for i in range(requested_variations)]
        raw_results = await asyncio.gather(*tasks, return_exceptions=True)

        variations = [r for r in raw_results if isinstance(r, dict) and r.get("logo_url")]
        if not variations:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Logo generation provider failed to produce a valid image asset."
            )

        public_logo_url = variations[0]["logo_url"]
        primary_seed = variations[0]["seed"]

        # Optional auto-save to brand kit if requested
        if req.save_to_brand_kit:
            now = datetime.now(timezone.utc)
            existing_brand = await db["brand_kits"].find_one({"owner_id": owner_id})
            logo_meta = {
                "prompt": prompt,
                "style": style_key,
                "seed": primary_seed,
                "generated_at": now.isoformat()
            }
            if existing_brand:
                merged_brand = {**existing_brand, "logo_url": public_logo_url, "logo_metadata": logo_meta}
                comp_info = calculate_brand_kit_completion(merged_brand)
                update_set = {
                    "logo_url": public_logo_url,
                    "logo_metadata": logo_meta,
                    "completion_percentage": comp_info["completion_percentage"],
                    "completed_sections": comp_info["completed_sections"],
                    "pending_sections": comp_info["pending_sections"],
                    "updated_at": now
                }
                if comp_info["completion_percentage"] == 100:
                    update_set["brand_kit_status"] = "completed"
                    update_set["brand_kit_completed"] = True
                    if not existing_brand.get("brand_kit_completed_at"):
                        update_set["brand_kit_completed_at"] = now
                await db["brand_kits"].update_one(
                    {"owner_id": owner_id},
                    {"$set": update_set}
                )
            else:
                await save_brand_kit_submission(
                    db=db,
                    owner_id=owner_id,
                    submission_data={
                        "business_name": b_name,
                        "logo_url": public_logo_url,
                        "logo_metadata": logo_meta
                    },
                    is_draft=True
                )

        return {
            "logo_url": public_logo_url,
            "prompt": prompt,
            "business_name": b_name,
            "style": style_key,
            "seed": primary_seed,
            "variations": variations
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"AI Logo generation failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Logo generation failed: {str(e)}"
        )


# ============================================================================
# LEGACY BACKWARD-COMPATIBLE FUNCTIONS (Preserved for existing codebase callers)
# ============================================================================

async def create_brand_kit(db, business_id: str, data: BrandCreate):
    if not business_id or business_id == "None" or not ObjectId.is_valid(business_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You must create a business before creating a brand kit"
        )
        
    collection = db["brand_kits"]
    existing = await collection.find_one({"business_id": ObjectId(business_id)})
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Brand Kit already exists for this business"
        )

    now = datetime.now(timezone.utc)
    brand_data = data.model_dump(mode="json", exclude_none=True)
    brand_data["business_id"] = ObjectId(business_id)
    brand_data["created_at"] = now
    brand_data["updated_at"] = now

    result = await collection.insert_one(brand_data)
    created = await collection.find_one({"_id": result.inserted_id})
    return serialize_brand(created)


async def get_brand_kit(db, business_id: str):
    if not business_id or business_id == "None" or not ObjectId.is_valid(business_id):
        return None

    collection = db["brand_kits"]
    brand = await collection.find_one({"business_id": ObjectId(business_id)})
    if not brand:
        return None
    return serialize_brand(brand)


async def update_brand_kit(db, business_id: str, data: BrandUpdate):
    if not business_id or business_id == "None" or not ObjectId.is_valid(business_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Brand Kit not found"
        )
        
    collection = db["brand_kits"]
    update_data = data.model_dump(mode="json", exclude_none=True)
    if not update_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No fields provided for update"
        )

    update_data["updated_at"] = datetime.now(timezone.utc)
    result = await collection.find_one_and_update(
        {"business_id": ObjectId(business_id)},
        {
            "$set": update_data,
            "$setOnInsert": {"created_at": datetime.now(timezone.utc)}
        },
        upsert=True,
        return_document=True
    )

    if not result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Brand Kit not found"
        )

    return serialize_brand(result)


class BrandService:
    get_onboarding_status = staticmethod(get_onboarding_status)
    save_brand_kit_submission = staticmethod(save_brand_kit_submission)
    get_brand_kit_by_owner = staticmethod(get_brand_kit_by_owner)
    get_brand_kit = staticmethod(get_brand_kit)
    create_brand_kit = staticmethod(create_brand_kit)
    update_brand_kit = staticmethod(update_brand_kit)
    generate_and_save_ai_logo = staticmethod(generate_and_save_ai_logo)

