from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Body, UploadFile, status
from app.core.security import get_current_user, require_influencer, CurrentUser
from app.core.database import get_database
from app.services.chat_service import ChatService
from app.services.chat_ws_manager import chat_ws_manager
from app.services.influencer_dashboard_service import (
    InfluencerDashboardService,
    STANDARD_BUSINESS_CATEGORIES,
    calculate_profile_completion_details,
    calculate_profile_score,
    sanitize_text,
    sanitize_string_list,
    validate_object_id,
    utc_now,
    to_iso,
)
from app.schemas.influencer_dashboard import (
    InfluencerDashboardResponse,
    InfluencerDashboardData,
    CreatorProfileSummary,
    DealSummary,
    BrandOfferSummary,
    EarningsSummary,
    PerformanceMetrics,
    RecentActivityItem,
    DashboardStatistics,
    SaveBusinessRequest,
    ActivityListResponse,
    NotificationListResponse,
    ProfileCompletionResponse,
    ProfileVerificationResponse,
)
import os
import uuid
from bson import ObjectId
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, List, Dict, Any
import asyncio
import logging
import os
import re
import uuid
from pydantic import BaseModel, Field
from app.schemas.influencer_onboarding import UsernameCheckResponse

logger = logging.getLogger(__name__)
from app.services.influencer_onboarding_service import InfluencerOnboardingService
from app.repositories.influencer_onboarding_repository import InfluencerOnboardingRepository

router = APIRouter(tags=["Influencer Profile & Dashboard"])

# =====================================================================
# BUSINESS CATEGORY TAXONOMY & NORMALIZATION
# =====================================================================

BUSINESS_CATEGORIES = [
    "Café and Restaurant",
    "Boutique and Fashion",
    "Salon and Beauty",
    "Fitness and Gym",
    "Local Shop",
    "Travel and Hospitality",
    "Education and Coaching",
    "Home and Lifestyle",
    "Startup and Other Services"
]

BUSINESS_CATEGORY_MAP = {
    # Café and Restaurant
    "cafe": "Café and Restaurant",
    "café": "Café and Restaurant",
    "restaurant": "Café and Restaurant",
    "café and restaurant": "Café and Restaurant",
    "cafe and restaurant": "Café and Restaurant",
    "food & beverages": "Café and Restaurant",
    "food & recipes": "Café and Restaurant",
    "food and travel": "Café and Restaurant",
    "bakery": "Café and Restaurant",

    # Boutique and Fashion
    "boutique": "Boutique and Fashion",
    "boutique and fashion": "Boutique and Fashion",
    "fashion & apparel": "Boutique and Fashion",
    "fashion & clothing": "Boutique and Fashion",
    "fashion & style": "Boutique and Fashion",
    "fashion & lifestyle": "Boutique and Fashion",
    "jewellery": "Boutique and Fashion",

    # Salon and Beauty
    "salon": "Salon and Beauty",
    "salon and beauty": "Salon and Beauty",
    "salon & beauty": "Salon and Beauty",
    "salon & spa": "Salon and Beauty",
    "beauty & skincare": "Salon and Beauty",
    "beauty & personal care": "Salon and Beauty",
    "haircare": "Salon and Beauty",

    # Fitness and Gym
    "fitness": "Fitness and Gym",
    "gym": "Fitness and Gym",
    "fitness and gym": "Fitness and Gym",
    "fitness & gym": "Fitness and Gym",
    "fitness & health": "Fitness and Gym",

    # Local Shop
    "local shop": "Local Shop",
    "local_shop": "Local Shop",
    "retail": "Local Shop",
    "grocery & supermarket": "Local Shop",
    "handlooms & crafts": "Local Shop",

    # Travel and Hospitality
    "travel": "Travel and Hospitality",
    "hospitality": "Travel and Hospitality",
    "travel and hospitality": "Travel and Hospitality",
    "travel & hospitality": "Travel and Hospitality",
    "travel & lifestyle": "Travel and Hospitality",
    "hotels & resorts": "Travel and Hospitality",
    "entertainment & leisure": "Travel and Hospitality",

    # Education and Coaching
    "education": "Education and Coaching",
    "coaching": "Education and Coaching",
    "education and coaching": "Education and Coaching",
    "education & coaching": "Education and Coaching",
    "education & learning": "Education and Coaching",

    # Home and Lifestyle
    "home and lifestyle": "Home and Lifestyle",
    "home & lifestyle": "Home and Lifestyle",
    "furniture & home": "Home and Lifestyle",
    "home & living": "Home and Lifestyle",

    # Startup and Other Services
    "startup": "Startup and Other Services",
    "startup and other services": "Startup and Other Services",
    "startup & other services": "Startup and Other Services",
    "tech": "Startup and Other Services",
    "tech & gadgets": "Startup and Other Services",
    "tech & gaming": "Startup and Other Services",
    "tech & electronics": "Startup and Other Services",
    "saas / software development": "Startup and Other Services",
    "other business / services": "Startup and Other Services",
    "general": "Startup and Other Services",
    "doctor": "Startup and Other Services",
    "healthcare & clinic": "Startup and Other Services"
}

def normalize_business_category(cat: Optional[str]) -> str:
    """Normalize any database or input category to one of the 9 standard business categories."""
    if not cat:
        return "Boutique and Fashion"
    c_lower = str(cat).strip().lower()
    return BUSINESS_CATEGORY_MAP.get(c_lower, cat)

def canonical_collaboration_status(status_str: Optional[str]) -> str:
    """Normalize any collaboration status into official uppercase enum."""
    if not status_str:
        return "REQUESTED"
    s = str(status_str).strip().upper()
    mapping = {
        "PENDING": "REQUESTED",
        "APPLIED": "REQUESTED",
        "REQUESTED": "REQUESTED",
        "ACCEPTED": "ACCEPTED",
        "ACTIVE": "IN_PROGRESS",
        "IN_PROGRESS": "IN_PROGRESS",
        "CONTENT_SUBMITTED": "PENDING_REVIEW",
        "REVISION_REQUESTED": "PENDING_REVIEW",
        "PENDING_REVIEW": "PENDING_REVIEW",
        "CHANGES_REQUESTED": "PENDING_REVIEW",
        "APPROVED": "COMPLETED",
        "PUBLISHED": "COMPLETED",
        "COMPLETED": "COMPLETED",
        "FINISHED": "COMPLETED",
        "REJECTED": "REJECTED",
        "CANCELLED": "CANCELLED",
        "CANCELED": "CANCELLED"
    }
    return mapping.get(s, s)


# =====================================================================
# CURATED SMALL BUSINESS OPPORTUNITIES ACROSS ALL 9 CATEGORIES
# =====================================================================

PLATFORM_DEFAULT_OPPORTUNITIES = [
    {
        "id": "opp-chai-bistro",
        "business": {
            "id": "biz-chai-bistro",
            "name": "Chai & Conversations Bistro Café",
            "logo": "https://images.unsplash.com/photo-1554118811-1e0d58224f24?auto=format&fit=crop&w=200&q=80",
            "category": "Café and Restaurant",
            "location": "Jaipur, India",
            "description": "Artisan specialty tea house, breakfast café and dessert lounge."
        },
        "campaign": {
            "id": "camp-chai-bistro",
            "title": "Aesthetic Evening Café Ambience & Monsoon Menu",
            "description": "Looking for lifestyle and food creators to capture the cozy cafe ambience, gourmet chai pairings, and signature artisan bakery items.",
            "niche": ["Café and Restaurant", "Food & Recipes", "Travel & Lifestyle"],
            "platforms": ["Instagram"],
            "collaboration_type": "Barter + Paid",
            "budget": 4500,
            "budget_display": "₹4,500 + Meal for Two",
            "duration": "10 Days",
            "target_audience": "Local youth, foodies, and cafe lovers in Jaipur",
            "deliverables": ["1 Aesthetic Reel (30-60s)", "2 Story Slides with Location Tag"],
            "status": "active",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        }
    },
    {
        "id": "opp-fabindia-style",
        "business": {
            "id": "biz-fabindia",
            "name": "Zari Heritage Boutique",
            "logo": "https://images.unsplash.com/photo-1544816155-12df9643f363?auto=format&fit=crop&w=200&q=80",
            "category": "Boutique and Fashion",
            "location": "Jaipur, India",
            "description": "Handcrafted ethnic apparel, block print collections, and festive designer wear."
        },
        "campaign": {
            "id": "camp-fabindia-festive",
            "title": "Festive Ethnic Wardrobe Showcase 2026",
            "description": "Looking for creative fashion and style creators to film vibrant styling reels featuring our handloom festive collection.",
            "niche": ["Boutique and Fashion", "Travel & Lifestyle"],
            "platforms": ["Instagram", "YouTube"],
            "collaboration_type": "Paid",
            "budget": 15000,
            "budget_display": "₹15,000",
            "duration": "14 Days",
            "target_audience": "Urban 18-35 ethnic fashion enthusiasts",
            "deliverables": ["1 Dedicated Reel (60s)", "2 Story Slides with Swipe Up"],
            "status": "active",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        }
    },
    {
        "id": "opp-glam-salon",
        "business": {
            "id": "biz-glam-salon",
            "name": "Glam & Glow Unisex Salon & Spa",
            "logo": "https://images.unsplash.com/photo-1560066984-138dadb4c035?auto=format&fit=crop&w=200&q=80",
            "category": "Salon and Beauty",
            "location": "Mumbai, India",
            "description": "Premier unisex hair styling studio, organic facial treatments, and modern spa rituals."
        },
        "campaign": {
            "id": "camp-glam-glow",
            "title": "Keratin & Glow Facial Transformation Experience",
            "description": "Document your complete salon makeover ritual including hair treatment and revitalizing glass-skin facial.",
            "niche": ["Salon and Beauty", "Boutique and Fashion"],
            "platforms": ["Instagram"],
            "collaboration_type": "Barter + Paid",
            "budget": 6000,
            "budget_display": "₹6,000 + Luxury Treatment",
            "duration": "7 Days",
            "target_audience": "Urban grooming and self-care enthusiasts",
            "deliverables": ["1 Before/After Transformation Reel", "3 Stories"],
            "status": "active",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        }
    },
    {
        "id": "opp-cult-fitness",
        "business": {
            "id": "biz-cult",
            "name": "IronFit Power Gym & CrossFit",
            "logo": "https://images.unsplash.com/photo-1517838277536-f5f99be501cd?auto=format&fit=crop&w=200&q=80",
            "category": "Fitness and Gym",
            "location": "Bengaluru, India",
            "description": "High-intensity functional training studio, strength equipment, and certified sports nutrition."
        },
        "campaign": {
            "id": "camp-cult-active",
            "title": "High-Performance 30-Day Fitness Challenge",
            "description": "Filming high-energy workout sessions testing strength facilities and highlighting community coaching.",
            "niche": ["Fitness and Gym", "Home and Lifestyle"],
            "platforms": ["Instagram", "YouTube"],
            "collaboration_type": "Paid",
            "budget": 20000,
            "budget_display": "₹20,000",
            "duration": "21 Days",
            "target_audience": "Fitness enthusiasts and athletes 20-40",
            "deliverables": ["1 Workout Reel", "2 Workout Stories"],
            "status": "active",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
        }
    },
    {
        "id": "opp-local-handlooms",
        "business": {
            "id": "biz-local-handlooms",
            "name": "Jaipur Royal Handlooms & Crafts",
            "logo": "https://images.unsplash.com/photo-1544816155-12df9643f363?auto=format&fit=crop&w=200&q=80",
            "category": "Local Shop",
            "location": "Jaipur, India",
            "description": "Local artisan collective offering authentic blue pottery, handmade block prints, and wooden decor."
        },
        "campaign": {
            "id": "camp-local-crafts",
            "title": "Shop Local: Artisan Craftsmanship & Blue Pottery Walkthrough",
            "description": "Showcase authentic Indian artisan handcrafted items and encourage shopping from verified local shop owners.",
            "niche": ["Local Shop", "Home and Lifestyle"],
            "platforms": ["Instagram"],
            "collaboration_type": "Paid",
            "budget": 8000,
            "budget_display": "₹8,000",
            "duration": "14 Days",
            "target_audience": "Conscious shoppers and lovers of traditional arts",
            "deliverables": ["1 Store Walkthrough Reel", "2 Product Stories"],
            "status": "active",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        }
    },
    {
        "id": "opp-heritage-resorts",
        "business": {
            "id": "biz-heritage",
            "name": "Heritage Haveli Staycation & Suites",
            "logo": "https://images.unsplash.com/photo-1566073771259-6a8506099945?auto=format&fit=crop&w=200&q=80",
            "category": "Travel and Hospitality",
            "location": "Jaipur & Udaipur, India",
            "description": "Luxury royal heritage palaces, desert camps, and boutique havelis."
        },
        "campaign": {
            "id": "camp-heritage-stay",
            "title": "Royal Heritage Weekend Experience",
            "description": "Inviting travel, lifestyle, and culture creators for a luxury weekend staycation and aesthetic content shoot.",
            "niche": ["Travel and Hospitality", "Café and Restaurant"],
            "platforms": ["Instagram", "YouTube"],
            "collaboration_type": "Barter + Paid",
            "budget": 35000,
            "budget_display": "Complimentary Stay + ₹15,000",
            "duration": "7 Days",
            "target_audience": "Luxury travellers and aesthetic lifestyle audiences",
            "deliverables": ["2 Experience Reels", "Daily Story Series"],
            "status": "active",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        }
    },
    {
        "id": "opp-apex-academy",
        "business": {
            "id": "biz-apex-academy",
            "name": "Apex Skills & Coaching Academy",
            "logo": "https://images.unsplash.com/photo-1524178232363-1fb2b075b655?auto=format&fit=crop&w=200&q=80",
            "category": "Education and Coaching",
            "location": "Delhi NCR, India",
            "description": "Professional upskilling, civil services coaching, and modern digital career programs."
        },
        "campaign": {
            "id": "camp-apex-coaching",
            "title": "Next-Gen Career Upskilling & Free Masterclass",
            "description": "Educate students and fresh graduates on high-demand AI, finance, and career development skills.",
            "niche": ["Education and Coaching", "Startup and Other Services"],
            "platforms": ["Instagram", "YouTube", "LinkedIn"],
            "collaboration_type": "Paid",
            "budget": 12000,
            "budget_display": "₹12,000",
            "duration": "14 Days",
            "target_audience": "Students, job seekers, and young professionals 18-28",
            "deliverables": ["1 Educational Reel", "1 Carousel Guide", "1 Story Set"],
            "status": "active",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        }
    },
    {
        "id": "opp-jaipur-furnishings",
        "business": {
            "id": "biz-jaipur-furnishings",
            "name": "Jaipur Furnishings & Living Studio",
            "logo": "https://images.unsplash.com/photo-1555041469-a586c61ea9bc?auto=format&fit=crop&w=200&q=80",
            "category": "Home and Lifestyle",
            "location": "Jaipur, India",
            "description": "Modern solid wood furniture, bespoke home decor, curtains, and luxury living essentials."
        },
        "campaign": {
            "id": "camp-jaipur-living",
            "title": "Minimalist Living Room Makeover Showcase",
            "description": "Capture realistic room transformations using contemporary wooden furniture and warm ambient home decor.",
            "niche": ["Home and Lifestyle", "Boutique and Fashion"],
            "platforms": ["Instagram"],
            "collaboration_type": "Paid",
            "budget": 18000,
            "budget_display": "₹18,000",
            "duration": "14 Days",
            "target_audience": "Homeowners, interior lovers, and newlyweds 24-45",
            "deliverables": ["1 Living Room Tour Reel", "2 Interior Stories"],
            "status": "active",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
        }
    },
    {
        "id": "opp-bytecraft-tech",
        "business": {
            "id": "biz-bytecraft-tech",
            "name": "ByteCraft Cloud Tech & Tools",
            "logo": "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?auto=format&fit=crop&w=200&q=80",
            "category": "Startup and Other Services",
            "location": "Pune, India",
            "description": "SaaS productivity tools, cloud billing, and AI business management software."
        },
        "campaign": {
            "id": "camp-bytecraft-tools",
            "title": "Automate Your Small Business with AI Tools",
            "description": "Create engaging, practical workflow walkthroughs demonstrating how local shop owners and startups save 10+ hours a week.",
            "niche": ["Startup and Other Services", "Education and Coaching"],
            "platforms": ["Instagram", "LinkedIn"],
            "collaboration_type": "Paid",
            "budget": 14000,
            "budget_display": "₹14,000",
            "duration": "14 Days",
            "target_audience": "Entrepreneurs, creators, and MSME business owners",
            "deliverables": ["1 Problem-Solution Reel", "1 LinkedIn Showcase Post"],
            "status": "active",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        }
    }
]


# =====================================================================
# DYNAMIC PROFILE COMPLETION
# =====================================================================

def calculate_profile_completion(
    data: Dict[str, Any],
    user_doc: Optional[Dict[str, Any]] = None,
    social_connections: Optional[List[Dict[str, Any]]] = None,
) -> int:
    details = calculate_profile_completion_details(data, user_doc, social_connections)
    return details["completion_percentage"]


def format_influencer_profile(
    doc: Dict[str, Any],
    user_doc: Optional[Dict[str, Any]] = None,
    completion_details: Optional[Dict[str, Any]] = None,
    ver_status: Optional[str] = None,
    connected_platforms: Optional[List[str]] = None,
) -> Dict[str, Any]:
    u = user_doc or {}
    user_id = str(doc.get("user_id") or u.get("_id") or "")
    profile_id = str(doc.get("_id") or doc.get("id") or user_id)

    full_name = doc.get("full_name") or doc.get("fullName") or doc.get("name") or u.get("name") or u.get("fullName") or ""
    username = doc.get("username") or u.get("username") or ""
    if username and isinstance(username, str):
        username = username.lstrip("@")

    bio = doc.get("bio") or ""
    niches = doc.get("niches") if isinstance(doc.get("niches"), list) else []
    niches = [str(n).strip() for n in niches if str(n).strip()]
    primary_niche = doc.get("primary_niche") or doc.get("category") or (niches[0] if niches else "")
    category = doc.get("category") or (normalize_business_category(primary_niche) if primary_niche else "")

    location = doc.get("location") or doc.get("city") or ""
    if any(bad in str(location).lower() for bad in ["none", "null"]):
        location = ""

    gender = doc.get("gender") or ""
    profile_image = (
        doc.get("profile_image")
        or doc.get("profileImageUrl")
        or u.get("profile_image")
        or u.get("profileImageUrl")
        or u.get("image")
        or ""
    )
    banner_image = (
        doc.get("banner_image")
        or doc.get("cover_image")
        or doc.get("bannerImageUrl")
        or doc.get("coverImageUrl")
        or ""
    )

    social_accounts = doc.get("social_accounts") or {}
    ig_data = social_accounts.get("instagram") or {}
    fb_data = social_accounts.get("facebook") or {}
    li_data = social_accounts.get("linkedin") or {}
    yt_data = social_accounts.get("youtube") or {}

    instagram_url = doc.get("instagram_url") or ig_data.get("url") or ""
    facebook_url = doc.get("facebook_url") or fb_data.get("url") or ""
    linkedin_url = doc.get("linkedin_url") or li_data.get("url") or ""
    youtube_url = doc.get("youtube_url") or yt_data.get("url") or ""

    followers = int(doc.get("follower_count") or doc.get("followers") or 0)
    engagement_rate = float(doc.get("engagement_rate") or 0.0)
    comp = completion_details or calculate_profile_completion_details(doc, user_doc)
    profile_completion = comp["completion_percentage"]
    portfolio = doc.get("portfolio") if isinstance(doc.get("portfolio"), list) else []
    effective_ver = (ver_status or doc.get("verification_status") or "UNVERIFIED").upper()
    conn_plats = connected_platforms if connected_platforms is not None else []
    expected_rate = float(doc.get("expectedPricePerPost") or doc.get("expected_rate") or 0)

    return {
        "id": profile_id,
        "user_id": user_id,
        "name": full_name,
        "fullName": full_name,
        "full_name": full_name,
        "username": username,
        "bio": bio,
        "niches": niches if niches else ([primary_niche] if primary_niche else []),
        "primary_niche": primary_niche,
        "category": category,
        "location": location,
        "gender": gender,
        "profileImageUrl": profile_image,
        "profile_image": profile_image,
        "banner_image": banner_image or None,
        "bannerImageUrl": banner_image,
        "coverImageUrl": banner_image,
        "cover_image": banner_image,
        "instagram_url": instagram_url,
        "facebook_url": facebook_url,
        "linkedin_url": linkedin_url,
        "youtube_url": youtube_url,
        "social_accounts": social_accounts,
        "connected_platforms": conn_plats,
        "verification_status": effective_ver,
        "is_social_verified": effective_ver == "VERIFIED",
        "portfolio": portfolio,
        "portfolio_count": len(portfolio),
        "followers": followers,
        "follower_count": followers,
        "engagement_rate": engagement_rate,
        "expectedPricePerPost": expected_rate,
        "expected_rate": expected_rate,
        "avatar_url": profile_image,
        "completion_percentage": profile_completion,
        "profile_completion": profile_completion,
        "profileCompletion": profile_completion,
        "completion_breakdown": comp["breakdown"],
        "onboarding_status": doc.get("onboarding_status", "COMPLETED" if username else "IN_PROGRESS"),
        "onboardingCompleted": bool(doc.get("onboardingCompleted", bool(username))),
        "status": doc.get("status", "ACTIVE"),
    }


async def _get_or_create_influencer_context(user_id: str):
    db = get_database()
    user_doc = None
    if ObjectId.is_valid(user_id):
        user_doc = await db["users"].find_one({"_id": ObjectId(user_id)})
    if not user_doc:
        user_doc = await db["users"].find_one({"$or": [{"_id": user_id}, {"id": user_id}]})

    profile_doc = await db["influencer_profiles"].find_one({"user_id": user_id})
    if not profile_doc and ObjectId.is_valid(user_id):
        profile_doc = await db["influencer_profiles"].find_one({"_id": ObjectId(user_id)})

    if not profile_doc:
        now = utc_now()
        u_name = (user_doc.get("name") if user_doc else None) or (user_doc.get("fullName") if user_doc else None) or ""
        u_user = (user_doc.get("username") if user_doc else None) or ""
        u_img = (user_doc.get("profileImageUrl") if user_doc else None) or (user_doc.get("image") if user_doc else None) or ""
        initial_doc = {
            "user_id": user_id,
            "full_name": u_name,
            "fullName": u_name,
            "username": u_user,
            "category": "",
            "primary_niche": "",
            "niches": [],
            "location": "",
            "bio": "",
            "profile_image": u_img,
            "banner_image": "",
            "cover_image": "",
            "portfolio": [],
            "social_accounts": {},
            "onboarding_status": "COMPLETED" if u_user else "IN_PROGRESS",
            "status": "ACTIVE",
            "created_at": now,
            "updated_at": now,
        }
        res = await db["influencer_profiles"].insert_one(initial_doc)
        profile_doc = await db["influencer_profiles"].find_one({"_id": res.inserted_id})

    ver_info = await InfluencerDashboardService.get_verification_and_social_status(
        user_id=user_id,
        profile_doc=profile_doc,
        db=db,
    )
    comp = calculate_profile_completion_details(profile_doc, user_doc, ver_info["raw_connections"])
    return db, user_doc, profile_doc, ver_info, comp


async def _extract_image_value_from_request(request: Request, user_id: str, kind: str, fallback_keys: List[str]) -> str:
    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in content_type:
        form = await request.form()
        upload = None
        for fk in ["file", "image", *fallback_keys]:
            candidate = form.get(fk)
            if candidate is not None and hasattr(candidate, "read"):
                upload = candidate
                break
            if isinstance(candidate, str) and candidate.strip():
                return sanitize_text(candidate, 1000)

        if upload is None:
            raise HTTPException(status_code=400, detail="No image file or URL provided")

        allowed_types = {"image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif"}
        if getattr(upload, "content_type", None) and upload.content_type.lower() not in allowed_types:
            raise HTTPException(status_code=400, detail="Unsupported image format. Allowed: PNG, JPEG, WEBP, GIF.")

        raw_bytes = await upload.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Uploaded image file is empty")
        if len(raw_bytes) > 5 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="Image size cannot exceed 5MB")

        orig_name = getattr(upload, "filename", "") or "image.png"
        ext = os.path.splitext(orig_name)[1].lower()
        if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            ext = ".png"
        save_dir = Path("uploads") / "influencers" / user_id
        save_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{kind}_{uuid.uuid4().hex[:12]}{ext}"
        with open(save_dir / fname, "wb") as f:
            f.write(raw_bytes)
        return f"/uploads/influencers/{user_id}/{fname}"

    try:
        payload = await request.json()
    except Exception:
        payload = {}

    if isinstance(payload, dict):
        for k in [*fallback_keys, "url", "image_url", "imageUrl"]:
            val = payload.get(k)
            if isinstance(val, str) and val.strip():
                cleaned = sanitize_text(val, 1200)
                if cleaned.startswith(("http://", "https://", "/uploads/", "data:image/")):
                    return cleaned
                raise HTTPException(status_code=400, detail="Invalid image URL format")

    raise HTTPException(status_code=400, detail="No valid image URL or file provided")


# =====================================================================
# 1. PROFILE RETRIEVAL & STATUS
# =====================================================================

@router.get("/influencer")
async def get_my_profile(current_user: CurrentUser = Depends(require_influencer)):
    user_id = str(getattr(current_user, "id", None) or (current_user.get("id") if isinstance(current_user, dict) else None))
    _, user_doc, profile_doc, ver_info, comp = await _get_or_create_influencer_context(user_id)
    formatted = format_influencer_profile(
        profile_doc,
        user_doc,
        completion_details=comp,
        ver_status=ver_info["verification_status"],
        connected_platforms=ver_info["connected_platforms"],
    )
    return {"success": True, "data": formatted}


@router.get("/influencer/profile/completion", response_model=ProfileCompletionResponse)
async def get_profile_completion_status(current_user: CurrentUser = Depends(require_influencer)):
    user_id = str(current_user.id)
    _, _, _, _, comp = await _get_or_create_influencer_context(user_id)
    return ProfileCompletionResponse(success=True, **comp)


@router.get("/influencer/profile/verification-status", response_model=ProfileVerificationResponse)
async def get_profile_verification_status(current_user: CurrentUser = Depends(require_influencer)):
    user_id = str(current_user.id)
    _, _, _, ver_info, _ = await _get_or_create_influencer_context(user_id)
    return ProfileVerificationResponse(
        success=True,
        verification_status=ver_info["verification_status"],
        is_social_verified=ver_info["is_social_verified"],
        connected_platforms=ver_info["connected_platforms"],
        social_accounts=ver_info["social_accounts"],
    )


# =====================================================================
# 2. PROFILE UPDATE
# =====================================================================

@router.get("/influencer/check-username", response_model=UsernameCheckResponse)
async def check_creator_username(
    username: str = Query(..., min_length=1, max_length=50, description="Proposed creator handle"),
    current_user: CurrentUser = Depends(get_current_user)
):
    user_id = str(getattr(current_user, "id", None) or (current_user.get("id") if isinstance(current_user, dict) else None))
    return await InfluencerOnboardingService.check_username_availability(username, user_id=user_id)


@router.put("/influencer")
@router.post("/influencer")
@router.patch("/influencer")
async def update_my_profile(profile_data: dict, current_user: CurrentUser = Depends(require_influencer)):
    user_id = str(getattr(current_user, "id", None) or (current_user.get("id") if isinstance(current_user, dict) else None))
    db = get_database()
    now = utc_now()

    existing = await db["influencer_profiles"].find_one({"user_id": user_id})

    clearable_str_fields = {
        "bio", "location", "instagram_url", "facebook_url",
        "linkedin_url", "youtube_url", "portfolio_url", "website",
    }
    clean_input: Dict[str, Any] = {}
    for k, v in profile_data.items():
        if k in ["_id", "id", "user_id", "created_at", "verification_status", "is_social_verified"]:
            continue
        if v is None:
            continue
        if isinstance(v, str) and not v.strip():
            if k in clearable_str_fields:
                clean_input[k] = ""
            # Otherwise never overwrite existing saved required fields with empty strings
            continue
        if isinstance(v, list) and len(v) == 0 and existing and existing.get(k):
            # Never overwrite existing list fields with empty arrays in partial updates
            continue
        clean_input[k] = v

    # Map name aliases
    if "name" in clean_input and not clean_input.get("full_name") and not clean_input.get("fullName"):
        clean_input["full_name"] = clean_input["name"]
        clean_input["fullName"] = clean_input["name"]
    elif "fullName" in clean_input and not clean_input.get("full_name"):
        clean_input["full_name"] = clean_input["fullName"]
    elif "full_name" in clean_input and not clean_input.get("fullName"):
        clean_input["fullName"] = clean_input["full_name"]

    # Map image & banner aliases
    if "profileImageUrl" in clean_input and not clean_input.get("profile_image"):
        clean_input["profile_image"] = clean_input["profileImageUrl"]
    elif "profile_image" in clean_input and not clean_input.get("profileImageUrl"):
        clean_input["profileImageUrl"] = clean_input["profile_image"]

    banner_val = (
        clean_input.get("banner_image")
        or clean_input.get("cover_image")
        or clean_input.get("bannerImageUrl")
        or clean_input.get("coverImageUrl")
    )
    if banner_val:
        sanitized_banner = sanitize_text(str(banner_val), 1200)
        clean_input["banner_image"] = sanitized_banner
        clean_input["cover_image"] = sanitized_banner
        clean_input["bannerImageUrl"] = sanitized_banner
        clean_input["coverImageUrl"] = sanitized_banner

    # Niches sanitization & primary_niche sync
    if "niches" in clean_input:
        sanitized_niches = sanitize_string_list(clean_input["niches"], max_items=10, max_item_len=60)
        if sanitized_niches:
            clean_input["niches"] = sanitized_niches
            if not clean_input.get("primary_niche") and not clean_input.get("category"):
                clean_input["primary_niche"] = sanitized_niches[0]
                clean_input["category"] = sanitized_niches[0]
        else:
            clean_input.pop("niches", None)

    if "category" in clean_input and not clean_input.get("primary_niche"):
        clean_input["primary_niche"] = sanitize_text(str(clean_input["category"]), 80)
        if not clean_input.get("niches"):
            clean_input["niches"] = [clean_input["primary_niche"]]
    elif "primary_niche" in clean_input and not clean_input.get("category"):
        clean_input["category"] = sanitize_text(str(clean_input["primary_niche"]), 80)
        if not clean_input.get("niches"):
            clean_input["niches"] = [clean_input["category"]]

    if clean_input.get("username") and isinstance(clean_input["username"], str):
        clean_input["username"] = clean_input["username"].lstrip("@")

    if "location" in clean_input:
        if clean_input["location"] == "":
            clean_input["location"] = ""
        else:
            loc_cleaned = sanitize_text(str(clean_input["location"]), 120)
            if not loc_cleaned or any(bad in loc_cleaned.lower() for bad in ["none", "null"]):
                clean_input.pop("location", None)
            else:
                clean_input["location"] = loc_cleaned

    # =========================================================================
    # BACKEND VALIDATION RULES
    # =========================================================================
    # 1. Full Name validation (2-100 characters)
    name_check = clean_input.get("fullName") or clean_input.get("full_name")
    if name_check is not None:
        trimmed_name = sanitize_text(str(name_check), 120)
        if len(trimmed_name) < 2:
            raise HTTPException(status_code=400, detail="Full name must be at least 2 characters long.")
        if len(trimmed_name) > 100:
            raise HTTPException(status_code=400, detail="Full name cannot exceed 100 characters.")
        clean_input["name"] = trimmed_name
        clean_input["fullName"] = trimmed_name
        clean_input["full_name"] = trimmed_name

    # 2. Username validation (required, 3-30 chars, alphanumeric + dots/underscores, uniqueness)
    if "username" in clean_input:
        raw_u = clean_input.get("username")
        if raw_u is None or str(raw_u).strip() == "":
            raise HTTPException(status_code=400, detail="Username is required.")
        u_name = str(raw_u).lstrip("@").strip()
        if not u_name:
            raise HTTPException(status_code=400, detail="Username cannot be just '@'. Please enter a valid handle.")
        if len(u_name) < 3 or len(u_name) > 30:
            raise HTTPException(status_code=400, detail="Username must be between 3 and 30 characters long.")
        if not re.match(r"^[a-zA-Z0-9._]+$", u_name):
            raise HTTPException(status_code=400, detail="Username can only contain alphanumeric characters, dots, and underscores.")
        is_taken = await InfluencerOnboardingRepository.check_username_exists(username=u_name, exclude_user_id=user_id)
        if is_taken:
            raise HTTPException(status_code=400, detail=f"The username '@{u_name}' is already taken by another creator.")
        clean_input["username"] = u_name

    # 3. Bio validation (max 1000 characters) & sanitization
    if "bio" in clean_input and clean_input["bio"]:
        bio_cleaned = sanitize_text(str(clean_input["bio"]), max_len=1001)
        if len(bio_cleaned) > 1000:
            raise HTTPException(status_code=400, detail="Bio cannot exceed 1000 characters.")
        clean_input["bio"] = bio_cleaned

    # 4. Average Engagement Rate validation (0% - 100% ONLY)
    if "engagement_rate" in clean_input and clean_input["engagement_rate"] not in (None, ""):
        try:
            eng_val = float(clean_input["engagement_rate"])
            if eng_val < 0 or eng_val > 100:
                raise HTTPException(
                    status_code=400,
                    detail="Average Engagement Rate must be a valid percentage between 0% and 100%."
                )
            clean_input["engagement_rate"] = round(eng_val, 2)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid value for Average Engagement Rate.")

    # 5. Total Follower Count validation (0 - 1,000,000,000)
    if "follower_count" in clean_input and clean_input["follower_count"] not in (None, ""):
        try:
            followers_val = int(clean_input["follower_count"])
            if followers_val < 0:
                raise HTTPException(status_code=400, detail="Follower count cannot be negative.")
            if followers_val > 1_000_000_000:
                raise HTTPException(status_code=400, detail="Follower count cannot exceed 1,000,000,000.")
            clean_input["follower_count"] = followers_val
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid value for Follower count.")

    # 6. Expected Rate per Reel validation (0 - 50,000,000)
    for price_key in ["expectedPricePerPost", "expected_rate", "expected_price_per_post"]:
        if price_key in clean_input and clean_input[price_key] not in (None, ""):
            try:
                rate_val = float(clean_input[price_key])
                if rate_val < 0:
                    raise HTTPException(status_code=400, detail="Expected rate per reel cannot be negative.")
                if rate_val > 50_000_000:
                    raise HTTPException(status_code=400, detail="Expected rate per reel cannot exceed ₹5,00,00,000.")
                clean_input[price_key] = rate_val
            except (ValueError, TypeError):
                raise HTTPException(status_code=400, detail=f"Invalid value for {price_key}.")

    # 7. Social profile URLs format validation
    url_pattern = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)
    for social_url_key in ["instagram_url", "facebook_url", "linkedin_url", "youtube_url"]:
        if clean_input.get(social_url_key):
            raw_url = str(clean_input[social_url_key]).strip()
            if raw_url and not url_pattern.match(raw_url) and not raw_url.startswith("@"):
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid URL format for {social_url_key.replace('_', ' ').title()}."
                )

    merged = dict(existing) if existing else {
        "user_id": user_id,
        "created_at": now,
    }
    merged.update(clean_input)
    merged["user_id"] = user_id
    merged["updated_at"] = now

    user_doc = await db["users"].find_one({"_id": ObjectId(user_id)}) if ObjectId.is_valid(user_id) else None
    ver_info = await InfluencerDashboardService.get_verification_and_social_status(
        user_id=user_id,
        profile_doc=merged,
        db=db,
    )
    comp = calculate_profile_completion_details(merged, user_doc, ver_info["raw_connections"])
    merged["profile_completion"] = comp["completion_percentage"]
    merged["completion_percentage"] = comp["completion_percentage"]

    if existing:
        await db["influencer_profiles"].update_one(
            {"_id": existing["_id"]},
            {"$set": merged},
        )
        updated = await db["influencer_profiles"].find_one({"_id": existing["_id"]})
    else:
        res = await db["influencer_profiles"].insert_one(merged)
        updated = await db["influencer_profiles"].find_one({"_id": res.inserted_id})

    # Sync identity fields to users collection for global consistency
    user_updates: Dict[str, Any] = {"updated_at": now}
    name_val = merged.get("full_name") or merged.get("fullName")
    if name_val:
        user_updates["name"] = name_val
        user_updates["fullName"] = name_val
    if merged.get("username"):
        user_updates["username"] = merged["username"]
    img_val = merged.get("profile_image") or merged.get("profileImageUrl")
    if img_val:
        user_updates["profileImageUrl"] = img_val
        user_updates["image"] = img_val

    if ObjectId.is_valid(user_id):
        await db["users"].update_one({"_id": ObjectId(user_id)}, {"$set": user_updates})
        user_doc = await db["users"].find_one({"_id": ObjectId(user_id)})

    if clean_input:
        changed_fields = sorted(
            {
                k for k in clean_input.keys()
                if k not in {"fullName", "profileImageUrl", "bannerImageUrl", "coverImageUrl", "updated_at"}
            }
        )
        await InfluencerDashboardService.record_activity(
            user_id=user_id,
            activity_type="profile_updated",
            title="Profile Updated",
            description=f"Updated creator profile ({', '.join(changed_fields[:5])})",
            meta={"updated_fields": changed_fields, "completion_percentage": comp["completion_percentage"]},
            db=db,
        )

    formatted = format_influencer_profile(
        updated,
        user_doc,
        completion_details=comp,
        ver_status=ver_info["verification_status"],
        connected_platforms=ver_info["connected_platforms"],
    )
    return {"success": True, "data": formatted, "message": "Profile updated successfully"}


@router.post("/influencer/profile/image")
@router.put("/influencer/profile/image")
async def update_profile_image(request: Request, current_user: CurrentUser = Depends(require_influencer)):
    user_id = str(current_user.id)
    image_url = await _extract_image_value_from_request(
        request,
        user_id=user_id,
        kind="avatar",
        fallback_keys=["profile_image", "profileImageUrl", "avatar_url"],
    )
    db, user_doc, profile_doc, ver_info, _ = await _get_or_create_influencer_context(user_id)
    now = utc_now()
    merged = dict(profile_doc)
    merged["profile_image"] = image_url
    merged["profileImageUrl"] = image_url
    merged["updated_at"] = now
    comp = calculate_profile_completion_details(merged, user_doc, ver_info["raw_connections"])
    merged["profile_completion"] = comp["completion_percentage"]
    merged["completion_percentage"] = comp["completion_percentage"]

    await db["influencer_profiles"].update_one(
        {"_id": profile_doc["_id"]},
        {"$set": {
            "profile_image": image_url,
            "profileImageUrl": image_url,
            "profile_completion": comp["completion_percentage"],
            "completion_percentage": comp["completion_percentage"],
            "updated_at": now,
        }},
    )
    if ObjectId.is_valid(user_id):
        await db["users"].update_one(
            {"_id": ObjectId(user_id)},
            {"$set": {"profileImageUrl": image_url, "image": image_url, "updated_at": now}},
        )
    await InfluencerDashboardService.record_activity(
        user_id=user_id,
        activity_type="profile_updated",
        title="Profile Photo Updated",
        description="Updated your creator profile picture.",
        meta={"field": "profile_image"},
        db=db,
    )
    updated = await db["influencer_profiles"].find_one({"_id": profile_doc["_id"]})
    formatted = format_influencer_profile(
        updated,
        user_doc,
        completion_details=comp,
        ver_status=ver_info["verification_status"],
        connected_platforms=ver_info["connected_platforms"],
    )
    return {"success": True, "data": formatted, "message": "Profile image updated successfully"}


@router.post("/influencer/profile/banner")
@router.put("/influencer/profile/banner")
async def update_banner_image(request: Request, current_user: CurrentUser = Depends(require_influencer)):
    user_id = str(current_user.id)
    banner_url = await _extract_image_value_from_request(
        request,
        user_id=user_id,
        kind="banner",
        fallback_keys=["banner_image", "cover_image", "bannerImageUrl", "coverImageUrl"],
    )
    db, user_doc, profile_doc, ver_info, comp = await _get_or_create_influencer_context(user_id)
    now = utc_now()
    await db["influencer_profiles"].update_one(
        {"_id": profile_doc["_id"]},
        {"$set": {
            "banner_image": banner_url,
            "cover_image": banner_url,
            "bannerImageUrl": banner_url,
            "coverImageUrl": banner_url,
            "updated_at": now,
        }},
    )
    await InfluencerDashboardService.record_activity(
        user_id=user_id,
        activity_type="profile_updated",
        title="Banner Image Updated",
        description="Updated your creator profile banner image.",
        meta={"field": "banner_image"},
        db=db,
    )
    updated = await db["influencer_profiles"].find_one({"_id": profile_doc["_id"]})
    formatted = format_influencer_profile(
        updated,
        user_doc,
        completion_details=comp,
        ver_status=ver_info["verification_status"],
        connected_platforms=ver_info["connected_platforms"],
    )
    return {"success": True, "data": formatted, "message": "Banner image updated successfully"}


@router.delete("/influencer/profile/banner")
async def clear_banner_image(current_user: CurrentUser = Depends(require_influencer)):
    user_id = str(current_user.id)
    db, user_doc, profile_doc, ver_info, comp = await _get_or_create_influencer_context(user_id)
    now = utc_now()
    await db["influencer_profiles"].update_one(
        {"_id": profile_doc["_id"]},
        {"$set": {
            "banner_image": "",
            "cover_image": "",
            "bannerImageUrl": "",
            "coverImageUrl": "",
            "updated_at": now,
        }},
    )
    updated = await db["influencer_profiles"].find_one({"_id": profile_doc["_id"]})
    formatted = format_influencer_profile(
        updated,
        user_doc,
        completion_details=comp,
        ver_status=ver_info["verification_status"],
        connected_platforms=ver_info["connected_platforms"],
    )
    return {"success": True, "data": formatted, "message": "Banner image cleared"}


# =====================================================================
# 3. DYNAMIC INFLUENCER DASHBOARD API
# =====================================================================

async def _build_influencer_dashboard_data(user_id: str) -> InfluencerDashboardData:
    db, user_doc, profile_doc, ver_info, comp = await _get_or_create_influencer_context(user_id)

    verification_status = ver_info["verification_status"]
    connected_platforms = ver_info["connected_platforms"]
    social_account_status: Dict[str, Any] = {}
    for plat in ["instagram", "facebook", "linkedin"]:
        p_info = ver_info["social_accounts"].get(plat) if isinstance(ver_info["social_accounts"], dict) else None
        if isinstance(p_info, dict) and p_info.get("connected"):
            social_account_status[plat] = {
                "connected": True,
                "status": p_info.get("verification_status", "VERIFIED"),
                "platform_account_id": p_info.get("platform_account_id"),
                "username": p_info.get("username"),
            }
        else:
            social_account_status[plat] = {
                "connected": False,
                "status": "NOT_CONNECTED",
                "platform_account_id": None,
                "username": None,
            }

    full_name = (
        profile_doc.get("full_name")
        or profile_doc.get("fullName")
        or profile_doc.get("name")
        or (user_doc.get("name") if user_doc else None)
        or ""
    )
    username = (profile_doc.get("username") or (user_doc.get("username") if user_doc else None) or "").lstrip("@")
    profile_image = (
        profile_doc.get("profile_image")
        or profile_doc.get("profileImageUrl")
        or (user_doc.get("profileImageUrl") if user_doc else None)
        or (user_doc.get("image") if user_doc else None)
        or ""
    )
    banner_image = (
        profile_doc.get("banner_image")
        or profile_doc.get("cover_image")
        or profile_doc.get("bannerImageUrl")
        or profile_doc.get("coverImageUrl")
        or None
    )
    bio = profile_doc.get("bio") or ""
    niches = sanitize_string_list(profile_doc.get("niches"), max_items=10)
    primary_niche = profile_doc.get("primary_niche") or profile_doc.get("category") or (niches[0] if niches else "")
    if not niches and primary_niche:
        niches = [primary_niche]
    location = profile_doc.get("location") or profile_doc.get("city") or ""
    gender = profile_doc.get("gender") or ""
    portfolio = profile_doc.get("portfolio") if isinstance(profile_doc.get("portfolio"), list) else []

    profile_summary = CreatorProfileSummary(
        user_id=user_id,
        name=full_name,
        full_name=full_name,
        username=username,
        profile_image=profile_image,
        bio=bio,
        primary_niche=primary_niche,
        niches=niches,
        location=location,
        gender=gender,
        banner_image=banner_image,
        cover_image=banner_image,
        verification_status=verification_status,
        completion_percentage=comp["completion_percentage"],
        profile_completion=comp["completion_percentage"],
        portfolio_count=len(portfolio),
        social_accounts=ver_info["social_accounts"],
        connected_platforms=connected_platforms,
    )

    stats, camp_docs, rec_res, act_res, unread_chat_count, unread_notif_count = await asyncio.gather(
        InfluencerDashboardService.compute_statistics(
            user_id=user_id,
            profile_doc=profile_doc,
            completion_percentage=comp["completion_percentage"],
            verification_status=verification_status,
            db=db,
        ),
        db["campaigns"].find(
            {"status": {"$in": ["active", "open", "published"]}},
            {"_id": 1, "name": 1, "title": 1, "business_id": 1, "niche": 1, "budget": 1, "platforms": 1, "duration": 1, "deliverables": 1, "collaboration_type": 1},
        ).sort("created_at", -1).limit(6).to_list(length=6),
        InfluencerDashboardService.list_recommended_businesses(
            user_id=user_id,
            page=1,
            limit=6,
            creator_niches=niches,
            db=db,
        ),
        InfluencerDashboardService.list_recent_activities(
            user_id=user_id,
            page=1,
            limit=10,
            profile_doc=profile_doc,
            db=db,
        ),
        InfluencerDashboardService.safe_unread_chat_count(user_id),
        InfluencerDashboardService.get_unread_notification_count(user_id, db=db),
    )

    # Batch-fetch referenced campaigns and businesses (eliminates N+1 loops)
    collab_camp_oids = [
        ObjectId(str(c["campaign_id"]))
        for c in stats["active_collab_docs"][:25]
        if c.get("campaign_id") and ObjectId.is_valid(str(c["campaign_id"]))
    ]
    all_biz_ids = [
        str(x.get("business_id") or "")
        for x in [*stats["active_collab_docs"][:25], *camp_docs]
        if x.get("business_id")
    ]
    biz_oids = [ObjectId(bid) for bid in set(all_biz_ids) if ObjectId.is_valid(bid)]
    biz_strs = list(set(all_biz_ids))

    camp_lookup_docs, biz_lookup_docs = await asyncio.gather(
        db["campaigns"].find({"_id": {"$in": collab_camp_oids}}, {"_id": 1, "name": 1, "title": 1}).to_list(length=len(collab_camp_oids)) if collab_camp_oids else asyncio.sleep(0, result=[]),
        db["businesses"].find(
            {"$or": [{"_id": {"$in": biz_oids}}, {"_id": {"$in": biz_strs}}, {"id": {"$in": biz_strs}}], "is_deleted": {"$ne": True}},
            {"_id": 1, "id": 1, "business_name": 1, "name": 1, "category": 1, "logo_url": 1, "logo": 1, "city": 1, "location": 1},
        ).to_list(length=max(1, len(biz_strs) * 2)) if biz_strs else asyncio.sleep(0, result=[]),
    )
    camp_map = {str(cm["_id"]): cm for cm in (camp_lookup_docs or [])}
    biz_map: Dict[str, Dict[str, Any]] = {}
    for bdoc in (biz_lookup_docs or []):
        biz_map[str(bdoc["_id"])] = bdoc
        if bdoc.get("id"):
            biz_map[str(bdoc["id"])] = bdoc

    active_deals: List[DealSummary] = []
    for c in stats["active_collab_docs"][:25]:
        camp_title = c.get("title") or "Business Collaboration"
        camp_id = str(c.get("campaign_id") or "")
        if camp_id and camp_id in camp_map:
            camp_title = camp_map[camp_id].get("name") or camp_map[camp_id].get("title") or camp_title

        biz_name = c.get("brand_name") or "Local Business Partner"
        biz_cat = "Local Shops"
        biz_logo = ""
        biz_loc = ""
        biz_id = str(c.get("business_id") or "")
        if biz_id and biz_id in biz_map:
            biz = biz_map[biz_id]
            biz_name = biz.get("business_name") or biz.get("name") or biz_name
            biz_cat = normalize_business_category(biz.get("category"))
            biz_logo = biz.get("logo_url") or biz.get("logo") or ""
            biz_loc = biz.get("city") or biz.get("location") or ""

        price = float(c.get("payout_amount") or c.get("agreed_price") or c.get("amount") or 0.0)
        deadline_val = c.get("deadline")
        active_deals.append(
            DealSummary(
                id=str(c["_id"]),
                title=camp_title,
                business_name=biz_name,
                business_category=biz_cat,
                business_logo=biz_logo,
                business_location=biz_loc or "India",
                budget=price,
                budget_display=f"₹{price:,.0f}" if price > 0 else "Barter",
                status=canonical_collaboration_status(c.get("status")),
                deadline=deadline_val.isoformat() if isinstance(deadline_val, datetime) else (str(deadline_val) if deadline_val else None),
                collaboration_type="Paid" if price > 0 else "Barter",
            )
        )

    applied_map = {
        str(a.get("campaign_id")): canonical_collaboration_status(a.get("status"))
        for a in stats["applications"]
        if a.get("campaign_id")
    }
    brand_offers: List[BrandOfferSummary] = []
    for c in camp_docs:
        cid = str(c["_id"])
        biz_name = "Local Business Partner"
        biz_cat = "Local Shops"
        biz_logo = ""
        biz_loc = "India"
        biz_id = str(c.get("business_id") or "")
        if biz_id and biz_id in biz_map:
            biz = biz_map[biz_id]
            biz_name = biz.get("business_name") or biz.get("name") or biz_name
            biz_cat = normalize_business_category(biz.get("category"))
            biz_logo = biz.get("logo_url") or biz.get("logo") or ""
            biz_loc = biz.get("city") or biz.get("location") or biz_loc

        b_val = float(c.get("budget") or 0.0)
        brand_offers.append(
            BrandOfferSummary(
                id=cid,
                title=c.get("name") or c.get("title") or "Campaign Collaboration",
                business_id=biz_id,
                business_name=biz_name,
                business_category=biz_cat,
                business_logo=biz_logo,
                business_location=biz_loc,
                niche=c.get("niche") or [biz_cat],
                budget=b_val,
                budget_display=f"₹{b_val:,.0f}" if b_val > 0 else "Performance Based",
                platforms=c.get("platforms") or ["Instagram"],
                duration=c.get("duration", "14 Days"),
                deliverables=c.get("deliverables") or [],
                collaboration_type=c.get("collaboration_type", "Paid"),
                is_applied=cid in applied_map,
                application_status=applied_map.get(cid),
            )
        )

    earnings = EarningsSummary(
        total_earnings=stats["total_earnings"],
        pending_payout=stats["pending_payouts"],
        completed_deals_count=stats["completed_collaborations"],
        currency="INR",
    )

    total_apps_count = len(stats["applications"])
    acc_rate = round((stats["completed_collaborations"] / total_apps_count * 100), 1) if total_apps_count > 0 else 0.0
    followers = int(profile_doc.get("followers") or profile_doc.get("follower_count") or 0)
    engagement_rate = float(profile_doc.get("engagement_rate") or 0.0)

    metrics = PerformanceMetrics(
        total_reach=followers,
        engagement_rate=engagement_rate,
        completed_collaborations=stats["completed_collaborations"],
        active_collaborations=stats["active_collaborations"],
        acceptance_rate=acc_rate,
    )

    recent_activity = [RecentActivityItem(**item) for item in act_res["items"]]

    dash_stats = DashboardStatistics(
        active_collaborations=stats["active_collaborations"],
        collaboration_requests=stats["collaboration_requests"],
        total_earnings=stats["total_earnings"],
        profile_score=stats["profile_score"],
        completed_collaborations=stats["completed_collaborations"],
        available_opportunities=stats["available_opportunities"] or len(rec_res["businesses"]),
        new_opportunities=len(rec_res["businesses"]),
    )

    return InfluencerDashboardData(
        profile=profile_summary,
        verification_status=verification_status,
        social_account_status=social_account_status,
        profile_completion=comp["completion_percentage"],
        active_collaborations_count=stats["active_collaborations"],
        collaboration_requests_count=stats["collaboration_requests"],
        earnings=earnings,
        recommended_business_opportunities=brand_offers,
        available_brand_offers=brand_offers,
        active_collaborations=active_deals,
        active_deals=active_deals,
        performance_metrics=metrics,
        recent_activity=recent_activity,
        unread_chat_count=unread_chat_count,
        unread_message_count=unread_chat_count,
        unread_notifications_count=unread_notif_count,
        statistics=dash_stats,
        recommended_businesses=rec_res["businesses"],
    )


@router.get("/influencer/dashboard", response_model=InfluencerDashboardResponse)
async def get_influencer_dashboard(current_user: CurrentUser = Depends(require_influencer)):
    """Return authoritative authenticated creator dashboard data backed strictly by MongoDB."""
    user_id = str(current_user.id)
    data = await _build_influencer_dashboard_data(user_id)
    return InfluencerDashboardResponse(success=True, data=data)


@router.get("/influencer/dashboard/summary")
async def get_influencer_dashboard_summary(current_user: CurrentUser = Depends(require_influencer)):
    """Return compact dashboard overview (profile + statistics + recent activity + recommended businesses)."""
    user_id = str(current_user.id)
    data = await _build_influencer_dashboard_data(user_id)
    profile_payload = {
        "name": data.profile.name,
        "full_name": data.profile.full_name,
        "username": data.profile.username,
        "profile_image": data.profile.profile_image or None,
        "banner_image": data.profile.banner_image,
        "location": data.profile.location,
        "niches": data.profile.niches,
        "verification_status": data.verification_status,
        "completion_percentage": data.profile_completion,
    }
    stats_payload = data.statistics.model_dump()
    payload = {
        "profile": profile_payload,
        "statistics": stats_payload,
        "recent_activity": [a.model_dump() for a in data.recent_activity],
        "recommended_businesses": data.recommended_businesses,
        "unread_notifications_count": data.unread_notifications_count,
        "unread_chat_count": data.unread_chat_count,
    }
    return {
        "success": True,
        **payload,
        "data": payload,
    }


# =====================================================================
# 4. BUSINESS OPPORTUNITIES API
# =====================================================================

@router.get("/influencer/opportunities")
async def get_opportunities(
    page: int = Query(1, ge=1),
    limit: int = Query(6, ge=1, le=50),
    search: Optional[str] = Query(None, description="Search by business name, title, or keywords"),
    category: Optional[str] = Query(None, description="Filter by business category"),
    niche: Optional[str] = Query(None, description="Alias for category"),
    location: Optional[str] = Query(None, description="Filter by city or location"),
    city: Optional[str] = Query(None, description="Alias for location"),
    platform: Optional[str] = Query(None, description="Instagram, YouTube, LinkedIn, etc."),
    collaboration_type: Optional[str] = Query(None, description="Paid, Barter, Product Promotion"),
    min_budget: Optional[float] = Query(None, ge=0),
    max_budget: Optional[float] = Query(None, ge=0),
    sort_by: Optional[str] = Query("latest", description="latest, recommended, budget_high, budget_low"),
    current_user: CurrentUser = Depends(get_current_user)
):
    """
    Search and filter active small business opportunities.
    Supports business name search, category, location, compensation range, and sorting.
    """
    user_id = str(current_user.id)
    db = get_database()

    # Effective filters
    eff_cat = (category or niche or "").strip()
    eff_loc = (location or city or "").strip()

    # 1. Fetch user's applied opportunity IDs
    applied_apps = await db["campaign_applications"].find({"influencer_id": user_id}).to_list(200)
    applied_map = {str(a.get("campaign_id")): canonical_collaboration_status(a.get("status")) for a in applied_apps}

    # 2. Gather active DB campaigns and real incoming collaboration opportunities
    db_items: List[Dict[str, Any]] = []
    seen_opp_keys: set = set()

    async def _resolve_opp_business(raw_biz_id: Any, raw_hirer_id: Any = None) -> Dict[str, Any]:
        b_doc = None
        kit_doc = None
        bid_str = str(raw_biz_id or "").strip()
        hid_str = str(raw_hirer_id or "").strip()
        if bid_str and ObjectId.is_valid(bid_str):
            b_doc = await db["businesses"].find_one({"_id": ObjectId(bid_str), "is_deleted": {"$ne": True}})
        if not b_doc and (bid_str or hid_str):
            lookup = hid_str or bid_str
            or_q: List[Dict[str, Any]] = [{"owner_id": lookup}, {"ownerId": lookup}, {"user_id": lookup}]
            if ObjectId.is_valid(lookup):
                or_q.extend([{"owner_id": ObjectId(lookup)}, {"ownerId": ObjectId(lookup)}, {"user_id": ObjectId(lookup)}])
            b_doc = await db["businesses"].find_one({"$or": or_q, "is_deleted": {"$ne": True}})
        if b_doc:
            real_bid = str(b_doc["_id"])
            owner_id = str(b_doc.get("owner_id") or b_doc.get("ownerId") or b_doc.get("user_id") or hid_str or "")
            kit_or: List[Dict[str, Any]] = [{"business_id": real_bid}, {"business_id": b_doc["_id"]}]
            if owner_id:
                kit_or.append({"owner_id": owner_id})
                if ObjectId.is_valid(owner_id):
                    kit_or.append({"owner_id": ObjectId(owner_id)})
            kit_doc = await db["brand_kits"].find_one({"$or": kit_or})
            b_name = (
                (kit_doc.get("business_name") if kit_doc else None)
                or b_doc.get("business_name")
                or b_doc.get("name")
                or ""
            ).strip()
            if b_name.lower() in {"unknown business", "unknown", "my business"}:
                b_name = ""
            return {
                "id": real_bid,
                "name": b_name or "Unavailable Business",
                "logo": (kit_doc.get("logo_url") if kit_doc else None) or b_doc.get("logo_url") or b_doc.get("logo"),
                "category": normalize_business_category((kit_doc.get("business_category") if kit_doc else None) or b_doc.get("category")),
                "location": b_doc.get("city") or b_doc.get("location") or "India",
                "description": (kit_doc.get("brand_story") if kit_doc else None) or b_doc.get("description") or "",
            }
        return {
            "id": bid_str or "unavailable",
            "name": "Unavailable Business",
            "logo": None,
            "category": "Other",
            "location": "India",
            "description": "",
        }

    # Query influencer_campaigns strictly for this creator or open/public campaigns
    prof_doc_opp = await db["influencer_profiles"].find_one({"user_id": user_id}, {"_id": 1})
    opp_uid_cands = [user_id] + ([str(prof_doc_opp["_id"])] if prof_doc_opp else [])
    cursor = db["influencer_campaigns"].find({
        "$or": [
            {"influencer_id": {"$in": opp_uid_cands}},
            {"influencer_id": None, "status": {"$in": ["pending", "active"]}},
            {"is_public": True, "status": {"$in": ["pending", "active"]}},
        ]
    }).sort("created_at", -1)
    db_camps = await cursor.to_list(50)

    for c in db_camps:
        cid = str(c["_id"])
        b_id = c.get("business_id")
        biz_meta = await _resolve_opp_business(b_id, c.get("user_id") or c.get("owner_id"))
        b_val = float(c.get("budget") or 0.0)
        seen_opp_keys.add(cid)
        db_items.append({
            "id": cid,
            "source": "campaign",
            "business": biz_meta,
            "campaign": {
                "id": cid,
                "title": c.get("name") or c.get("title") or f"Commercial Showcase with {biz_meta['name']}",
                "description": c.get("ai_pitch_message") or c.get("description") or "Collaborate on sponsored reels, stories, and authentic reviews.",
                "niche": [biz_meta["category"]],
                "platforms": c.get("platforms") or ["Instagram"],
                "collaboration_type": c.get("collaboration_type") or "Paid",
                "budget": b_val,
                "budget_display": f"₹{int(b_val):,}",
                "duration": c.get("duration") or "14 Days",
                "target_audience": "Engaged local and online shoppers",
                "deliverables": c.get("deliverables") or ["1 Dedicated Reel", "2 Stories"],
                "status": "active",
                "created_at": c.get("created_at", datetime.now(timezone.utc)).isoformat() if isinstance(c.get("created_at"), datetime) else str(c.get("created_at"))
            },
            "is_applied": cid in applied_map,
            "application_status": applied_map.get(cid)
        })

    # Include real incoming BUSINESS_TO_INFLUENCER collaboration requests
    inf_prof = await db["influencer_profiles"].find_one({"user_id": user_id})
    hr_or: List[Dict[str, Any]] = [{"influencer_user_id": user_id}, {"influencer_id": user_id}]
    if inf_prof:
        hr_or.append({"influencer_id": str(inf_prof["_id"])})
    incoming_hrs = await db["hiring_requests"].find({"$or": hr_or}).sort("created_at", -1).to_list(50)
    for hr in incoming_hrs:
        hr_dir = str(hr.get("direction") or ("INFLUENCER_TO_BUSINESS" if str(hr.get("initiated_by") or "").lower() == "influencer" else "BUSINESS_TO_INFLUENCER")).upper()
        if hr_dir != "BUSINESS_TO_INFLUENCER":
            continue
        hr_status = str(canonical_collaboration_status(hr.get("status")) or "").upper()
        if hr_status not in {"PENDING", "NEGOTIATION"}:
            continue
        hr_id = str(hr["_id"])
        camp_ref = str(hr.get("campaign_id") or "")
        if camp_ref and camp_ref in seen_opp_keys:
            continue
        biz_meta = await _resolve_opp_business(hr.get("business_id"), hr.get("hirer_id"))
        if biz_meta["name"] == "Unavailable Business" and hr.get("business_name") and str(hr.get("business_name")).strip().lower() not in {"unknown business", "unknown", "my business"}:
            biz_meta["name"] = str(hr["business_name"]).strip()
        b_val = float(hr.get("proposed_budget") or hr.get("proposed_compensation") or 0.0)
        db_items.append({
            "id": hr_id,
            "hiring_request_id": hr_id,
            "source": "collaboration_request",
            "business": biz_meta,
            "campaign": {
                "id": camp_ref or hr_id,
                "title": hr.get("campaign_title") or hr.get("campaign_name") or f"Collaboration with {biz_meta['name']}",
                "description": hr.get("campaign_description") or hr.get("campaign_objectives") or "",
                "niche": [biz_meta["category"]],
                "platforms": hr.get("platforms") or ["Instagram"],
                "collaboration_type": hr.get("collaboration_type") or "Paid",
                "budget": b_val,
                "budget_display": f"₹{int(b_val):,}",
                "duration": hr.get("expected_timeline") or "Flexible",
                "target_audience": "Brand Audience",
                "deliverables": hr.get("deliverables") or ["1 Sponsored Post"],
                "status": hr_status.lower(),
                "created_at": hr.get("created_at", datetime.now(timezone.utc)).isoformat() if isinstance(hr.get("created_at"), datetime) else str(hr.get("created_at"))
            },
            "is_applied": True,
            "application_status": hr_status
        })

    all_items = list(db_items)

    # 3. Filtering
    filtered = []
    for item in all_items:
        camp = item["campaign"]
        biz = item["business"]

        # Search by business name, title or description
        if search:
            s = search.lower().strip()
            text_corpus = f"{biz['name']} {camp['title']} {camp.get('description', '')} {biz.get('category', '')} {biz.get('description', '')}".lower()
            if s not in text_corpus:
                continue

        # Category / niche filter
        if eff_cat and eff_cat.lower() != "all":
            norm_filter_cat = normalize_business_category(eff_cat).lower()
            biz_norm_cat = normalize_business_category(biz.get("category", "")).lower()
            camp_niches = [normalize_business_category(n).lower() for n in camp.get("niche", [])]
            if norm_filter_cat != biz_norm_cat and norm_filter_cat not in camp_niches:
                continue

        # Location / city filter
        if eff_loc and eff_loc.lower() != "all":
            loc_s = eff_loc.lower().strip()
            biz_loc_str = str(biz.get("location", "")).lower()
            if loc_s not in biz_loc_str:
                continue

        # Platform filter
        if platform and platform.lower() != "all":
            plat_lower = platform.lower()
            camp_plats = [p.lower() for p in camp.get("platforms", [])]
            if plat_lower not in camp_plats:
                continue

        # Collaboration type
        if collaboration_type and collaboration_type.lower() != "all":
            ct = collaboration_type.lower()
            item_ct = str(camp.get("collaboration_type", "")).lower()
            if ct not in item_ct:
                continue

        # Budget range
        budget_num = float(camp.get("budget", 0))
        if min_budget is not None and budget_num < min_budget:
            continue
        if max_budget is not None and budget_num > max_budget:
            continue

        filtered.append(item)

    # 4. Sorting
    if sort_by == "budget_high":
        filtered.sort(key=lambda x: float(x["campaign"].get("budget", 0)), reverse=True)
    elif sort_by == "budget_low":
        filtered.sort(key=lambda x: float(x["campaign"].get("budget", 0)))
    elif sort_by == "recommended":
        # Prioritize opportunities matching creator's primary niche
        creator_profile = await db["influencer_profiles"].find_one({"user_id": user_id}) or {}
        c_niche = normalize_business_category(creator_profile.get("primary_niche") or creator_profile.get("category")).lower()
        filtered.sort(key=lambda x: 1 if normalize_business_category(x["business"].get("category", "")).lower() == c_niche else 2)
    else:  # latest
        filtered.sort(key=lambda x: str(x["campaign"].get("created_at", "")), reverse=True)

    # 5. Pagination
    total = len(filtered)
    total_pages = max(1, (total + limit - 1) // limit)
    start_idx = (page - 1) * limit
    paginated_items = filtered[start_idx:start_idx + limit]

    return {
        "success": True,
        "data": {
            "items": paginated_items,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "total_pages": total_pages
            }
        }
    }


@router.get("/influencer/opportunities/{opportunity_id}")
async def get_opportunity_by_id(opportunity_id: str, current_user: CurrentUser = Depends(get_current_user)):
    user_id = str(current_user.id)
    db = get_database()

    applied = await db["campaign_applications"].find_one({
        "influencer_id": user_id,
        "campaign_id": opportunity_id
    })
    app_status = canonical_collaboration_status(applied.get("status")) if applied else None

    # Search in curated default opportunities
    for opp in PLATFORM_DEFAULT_OPPORTUNITIES:
        if opp["id"] == opportunity_id or opp["campaign"]["id"] == opportunity_id:
            res = dict(opp)
            res["is_applied"] = applied is not None
            res["application_status"] = app_status
            return {"success": True, "data": res}

    # Search in DB
    if ObjectId.is_valid(opportunity_id):
        camp = await db["influencer_campaigns"].find_one({"_id": ObjectId(opportunity_id)})
        if not camp:
            camp = await db["campaigns"].find_one({"_id": ObjectId(opportunity_id)})
        if camp:
            b_id = camp.get("business_id")
            business_name = "Local Business Partner"
            business_cat = "Boutique and Fashion"
            business_loc = "India"
            business_logo = "https://images.unsplash.com/photo-1544816155-12df9643f363?auto=format&fit=crop&w=200&q=80"
            business_desc = "Verified Business Partner on DhandaGrow"

            if b_id and ObjectId.is_valid(b_id):
                b_doc = await db["businesses"].find_one({"_id": ObjectId(b_id)})
                if b_doc:
                    business_name = b_doc.get("name") or b_doc.get("business_name") or business_name
                    business_cat = normalize_business_category(b_doc.get("category"))
                    business_loc = b_doc.get("city") or b_doc.get("location") or business_loc
                    business_logo = b_doc.get("logo") or b_doc.get("logo_url") or business_logo
                    business_desc = b_doc.get("description") or business_desc

            b_val = float(camp.get("budget", 5000))
            item = {
                "id": str(camp["_id"]),
                "business": {
                    "id": str(b_id or "biz-default"),
                    "name": business_name,
                    "logo": business_logo,
                    "category": business_cat,
                    "location": business_loc,
                    "description": business_desc
                },
                "campaign": {
                    "id": str(camp["_id"]),
                    "title": camp.get("name") or camp.get("title") or "Commercial Showcase",
                    "description": camp.get("ai_pitch_message") or "Collaborate on sponsored reels and stories.",
                    "niche": [business_cat],
                    "platforms": camp.get("platforms") or ["Instagram"],
                    "collaboration_type": camp.get("collaboration_type", "Paid"),
                    "budget": b_val,
                    "budget_display": f"₹{int(b_val):,}",
                    "duration": camp.get("duration", "14 Days"),
                    "target_audience": "Urban engaged audiences",
                    "deliverables": camp.get("deliverables") or ["1 Reel", "2 Stories"],
                    "status": "active",
                    "created_at": str(camp.get("created_at"))
                },
                "is_applied": applied is not None,
                "application_status": app_status
            }
            return {"success": True, "data": item}

    raise HTTPException(status_code=404, detail="Opportunity not found")


# =====================================================================
# 5. COLLABORATION APIS (REQUESTED, ACCEPTED, IN_PROGRESS, COMPLETED, etc.)
# =====================================================================

@router.get("/influencer/collaborations")
async def list_collaborations(
    status: Optional[str] = Query(None, description="REQUESTED, ACCEPTED, IN_PROGRESS, PENDING_REVIEW, COMPLETED, REJECTED, CANCELLED"),
    current_user: CurrentUser = Depends(get_current_user)
):
    """
    List all collaborations for the authenticated creator.
    Supports status filtering and attaches full business & campaign context.
    """
    user_id = str(current_user.id)
    db = get_database()

    prof_doc = await db["influencer_profiles"].find_one({"user_id": user_id}, {"_id": 1})
    inf_id_cands = [user_id] + ([str(prof_doc["_id"])] if prof_doc else [])

    # 1. Fetch from collaborations collection
    collabs = await db["collaborations"].find({"influencer_id": {"$in": inf_id_cands}}).sort("created_at", -1).to_list(100)

    # 2. Fetch pending or rejected applications not yet converted to active collaborations
    apps = await db["campaign_applications"].find({"influencer_id": {"$in": inf_id_cands}}).sort("created_at", -1).to_list(100)

    # Track seen collaboration & hiring_request IDs to avoid duplicate rows
    seen_ids = set()
    seen_hr_ids = set()
    results = []

    for c in collabs:
        cid = str(c["_id"])
        seen_ids.add(cid)
        if c.get("hiring_request_id"):
            seen_hr_ids.add(str(c["hiring_request_id"]))
        c_status = canonical_collaboration_status(c.get("status"))

        # Filter by status if specified
        if status and status.upper() != "ALL" and c_status != status.upper():
            continue

        # Attach business details
        b_id = c.get("business_id")
        biz_owner_uid = str(c.get("hirer_id") or "")
        business_info = {
            "id": str(b_id or ""),
            "owner_id": biz_owner_uid,
            "name": "Local Business Partner",
            "category": "Small Business",
            "location": "India",
            "logo": ""
        }
        if b_id and ObjectId.is_valid(b_id):
            b_doc = await db["businesses"].find_one({"_id": ObjectId(b_id)})
            if b_doc:
                biz_owner_uid = str(b_doc.get("owner_id") or b_doc.get("user_id") or biz_owner_uid)
                business_info["owner_id"] = biz_owner_uid
                business_info["name"] = b_doc.get("name") or b_doc.get("business_name") or business_info["name"]
                business_info["category"] = normalize_business_category(b_doc.get("category"))
                business_info["location"] = b_doc.get("city") or b_doc.get("location") or business_info["location"]
                business_info["logo"] = b_doc.get("logo") or b_doc.get("logo_url") or ""

        price = float(c.get("agreed_price") or 0.0)
        hr_ref = str(c.get("hiring_request_id") or cid)
        ag_doc = await db["marketplace_agreements"].find_one(
            {"hiring_request_id": {"$in": list({hr_ref, cid})}}
        )
        ag_sigs = (ag_doc.get("signatures") or {}) if ag_doc else {}
        results.append({
            "id": cid,
            "collaboration_id": cid,
            "hiring_request_id": hr_ref,
            "campaign_id": str(c.get("campaign_id") or ""),
            "business_id": str(b_id or ""),
            "business_user_id": biz_owner_uid,
            "business": business_info,
            "business_name": business_info["name"],
            "business_category": business_info["category"],
            "business_location": business_info["location"],
            "business_logo": business_info["logo"],
            "campaign_title": c.get("campaign_name") or "Business Collaboration",
            "agreed_price": price,
            "budget": price,
            "budget_display": f"₹{price:,.0f}" if price > 0 else "Barter",
            "deliverables": c.get("deliverables") or ["1 Reel"],
            "status": c_status,
            "canonical_status": c_status,
            "agreement_number": ag_doc.get("agreement_number") if ag_doc else c.get("agreement_number"),
            "agreement_status": ag_doc.get("status") if ag_doc else c.get("agreement_status"),
            "hirer_signed": bool((ag_sigs.get("hirer") or {}).get("signed")),
            "influencer_signed": bool((ag_sigs.get("influencer") or {}).get("signed")),
            "admin_approval": ag_doc.get("admin_approval") if ag_doc else None,
            "deadline": c["deadline"].isoformat() if c.get("deadline") else None,
            "created_at": c["created_at"].isoformat() if c.get("created_at") else datetime.now(timezone.utc).isoformat()
        })

    # Add standalone applications (REQUESTED or REJECTED)
    for a in apps:
        aid = str(a["_id"])
        c_status = canonical_collaboration_status(a.get("status"))

        if status and status.upper() != "ALL" and c_status != status.upper():
            continue

        camp_id = str(a.get("campaign_id") or "")
        # Avoid duplicate if already represented in collabs
        if any(r["campaign_id"] == camp_id for r in results):
            continue

        b_id = a.get("business_id")
        biz_owner_uid = ""
        business_info = {
            "id": str(b_id or ""),
            "owner_id": "",
            "name": "Local Business Partner",
            "category": "Small Business",
            "location": "India",
            "logo": ""
        }
        if b_id and ObjectId.is_valid(b_id):
            b_doc = await db["businesses"].find_one({"_id": ObjectId(b_id)})
            if b_doc:
                biz_owner_uid = str(b_doc.get("owner_id") or b_doc.get("user_id") or "")
                business_info["owner_id"] = biz_owner_uid
                business_info["name"] = b_doc.get("name") or b_doc.get("business_name") or business_info["name"]
                business_info["category"] = normalize_business_category(b_doc.get("category"))
                business_info["location"] = b_doc.get("city") or b_doc.get("location") or business_info["location"]
                business_info["logo"] = b_doc.get("logo") or b_doc.get("logo_url") or ""

        b_budget = float(a.get("proposed_budget") or a.get("proposed_price") or 0.0)
        ag_doc = await db["marketplace_agreements"].find_one({"hiring_request_id": aid})
        ag_sigs = (ag_doc.get("signatures") or {}) if ag_doc else {}
        app_camp_title = a.get("campaign_title") or a.get("campaign_name") or ""
        if not app_camp_title and camp_id and ObjectId.is_valid(camp_id):
            ic_doc = await db["influencer_campaigns"].find_one({"_id": ObjectId(camp_id)})
            if ic_doc:
                raw_pitch = str(ic_doc.get("ai_pitch_message") or "")
                if raw_pitch.startswith("[Campaign:") and "]" in raw_pitch:
                    app_camp_title = raw_pitch.split("]", 1)[0].replace("[Campaign:", "").strip()
                app_camp_title = app_camp_title or ic_doc.get("campaign_title") or ic_doc.get("name") or ""
                if b_budget <= 0:
                    b_budget = float(ic_doc.get("budget") or 0.0)
        results.append({
            "id": aid,
            "collaboration_id": aid,
            "hiring_request_id": aid,
            "campaign_id": camp_id,
            "business_id": str(b_id or ""),
            "business_user_id": biz_owner_uid,
            "business": business_info,
            "business_name": business_info["name"],
            "business_category": business_info["category"],
            "business_location": business_info["location"],
            "business_logo": business_info["logo"],
            "campaign_title": app_camp_title or "Collaboration Proposal",
            "agreed_price": b_budget,
            "budget": b_budget,
            "budget_display": f"₹{b_budget:,.0f}" if b_budget > 0 else "Negotiable",
            "deliverables": a.get("deliverables") or ["1 Reel"],
            "status": c_status,
            "canonical_status": c_status,
            "agreement_number": ag_doc.get("agreement_number") if ag_doc else None,
            "agreement_status": ag_doc.get("status") if ag_doc else None,
            "hirer_signed": bool((ag_sigs.get("hirer") or {}).get("signed")),
            "influencer_signed": bool((ag_sigs.get("influencer") or {}).get("signed")),
            "deadline": None,
            "created_at": a["created_at"].isoformat() if a.get("created_at") else datetime.now(timezone.utc).isoformat()
        })

    # Merge shared hiring_requests not already represented in collaborations
    from app.services.marketplace_service import MarketplaceService
    prof_doc = await db["influencer_profiles"].find_one({"user_id": user_id})
    hr_or = [{"influencer_user_id": user_id}, {"influencer_id": user_id}]
    if prof_doc:
        hr_or.append({"influencer_id": str(prof_doc["_id"])})
    hr_docs = await db["hiring_requests"].find({"$or": hr_or}).sort("created_at", -1).to_list(100)
    for hr in hr_docs:
        hr_id = str(hr["_id"])
        if hr_id in seen_hr_ids:
            continue
        formatted_hr = await MarketplaceService.format_collaboration_request(
            hr, viewer_user_id=user_id, viewer_role="influencer", db=db
        )
        if status and status.upper() != "ALL":
            req_st = formatted_hr["status"]
            filter_st = status.upper()
            if req_st != filter_st and not (filter_st == "REQUESTED" and req_st == "PENDING"):
                continue
        results.append(formatted_hr)

    return {"success": True, "data": results}


@router.get("/influencer/collaborations/{collaboration_id}")
async def get_collaboration_by_id(
    collaboration_id: str,
    current_user: CurrentUser = Depends(get_current_user)
):
    """
    Retrieve single collaboration by ID.
    Strictly validates business and creator permissions.
    """
    user_id = str(current_user.id)
    db = get_database()

    if ObjectId.is_valid(collaboration_id):
        hr_match = await db["hiring_requests"].find_one({"_id": ObjectId(collaboration_id)})
        if hr_match:
            from app.services.marketplace_service import MarketplaceService
            role = str(getattr(current_user, "role", "") or "").lower()
            detail = await MarketplaceService.get_collaboration_request_detail(
                request_id=collaboration_id,
                user_id=user_id,
                user_role=role,
                db=db,
            )
            return {"success": True, "data": detail}

    doc = None
    is_collab = False

    if ObjectId.is_valid(collaboration_id):
        doc = await db["collaborations"].find_one({"_id": ObjectId(collaboration_id)})
        if doc:
            is_collab = True
        else:
            doc = await db["campaign_applications"].find_one({"_id": ObjectId(collaboration_id)})

    if not doc:
        doc = await db["campaign_applications"].find_one({"$or": [{"_id": collaboration_id}, {"id": collaboration_id}]})

    if not doc:
        raise HTTPException(status_code=404, detail="Collaboration not found")

    # Security check: Creator must be the influencer OR user must own the business
    influencer_id = str(doc.get("influencer_id") or "")
    business_id = str(doc.get("business_id") or "")

    is_creator = (influencer_id == user_id)
    is_biz_owner = False
    if business_id and ObjectId.is_valid(business_id):
        biz_doc = await db["businesses"].find_one({"_id": ObjectId(business_id)})
        if biz_doc and str(biz_doc.get("owner_id")) == user_id:
            is_biz_owner = True

    if not is_creator and not is_biz_owner:
        raise HTTPException(status_code=403, detail="You are not authorized to view this collaboration")

    # Attach business info
    business_info = {
        "id": business_id,
        "name": "Local Business Partner",
        "category": "Small Business",
        "location": "India",
        "logo": ""
    }
    if business_id and ObjectId.is_valid(business_id):
        b_doc = await db["businesses"].find_one({"_id": ObjectId(business_id)})
        if b_doc:
            business_info["name"] = b_doc.get("name") or b_doc.get("business_name") or business_info["name"]
            business_info["category"] = normalize_business_category(b_doc.get("category"))
            business_info["location"] = b_doc.get("city") or b_doc.get("location") or business_info["location"]
            business_info["logo"] = b_doc.get("logo") or b_doc.get("logo_url") or ""

    c_status = canonical_collaboration_status(doc.get("status"))
    price = float(doc.get("agreed_price") or doc.get("proposed_budget") or 0.0)

    result = {
        "id": str(doc["_id"]),
        "collaboration_id": str(doc["_id"]),
        "campaign_id": str(doc.get("campaign_id") or ""),
        "business_id": business_id,
        "business": business_info,
        "business_name": business_info["name"],
        "business_category": business_info["category"],
        "business_location": business_info["location"],
        "business_logo": business_info["logo"],
        "influencer_id": influencer_id,
        "agreed_price": price,
        "budget_display": f"₹{price:,.0f}" if price > 0 else "Barter",
        "deliverables": doc.get("deliverables") or ["1 Reel"],
        "status": c_status,
        "canonical_status": c_status,
        "deadline": doc["deadline"].isoformat() if doc.get("deadline") else None,
        "created_at": doc["created_at"].isoformat() if doc.get("created_at") else datetime.now(timezone.utc).isoformat()
    }
    return {"success": True, "data": result}


@router.post("/influencer/opportunities/{collaboration_id}/apply")
async def apply_for_collaboration(
    collaboration_id: str,
    payload: dict,
    current_user: CurrentUser = Depends(get_current_user)
):
    """
    Apply for a business collaboration or opportunity.
    Enforces uniqueness (prevents duplicate applications).
    Sets initial status to REQUESTED.
    """
    user_id = str(current_user.id)
    db = get_database()
    now = datetime.now(timezone.utc)

    # 1. Prevent duplicate active applications
    existing = await db["campaign_applications"].find_one({
        "campaign_id": collaboration_id,
        "influencer_id": user_id
    })
    if existing:
        curr_status = canonical_collaboration_status(existing.get("status"))
        if curr_status in ["REQUESTED", "ACCEPTED", "IN_PROGRESS", "COMPLETED"]:
            raise HTTPException(
                status_code=400,
                detail=f"Already applied to this collaboration opportunity (Status: {curr_status})"
            )

    pitch_message = (payload.get("pitch_message") or payload.get("message") or "").strip()
    if not pitch_message or len(pitch_message) < 5:
        raise HTTPException(status_code=400, detail="Please provide a pitch message (at least 5 characters).")

    # 2. Resolve creator profile
    inf_profile = await db["influencer_profiles"].find_one({"user_id": user_id}) or {}
    inf_name = inf_profile.get("fullName") or inf_profile.get("full_name") or getattr(current_user, "name", "Creator")
    inf_username = inf_profile.get("username") or ""

    # 3. Resolve business ID from campaign if available
    business_id = payload.get("business_id")
    if not business_id and ObjectId.is_valid(collaboration_id):
        camp = await db["campaigns"].find_one({"_id": ObjectId(collaboration_id)})
        if not camp:
            camp = await db["influencer_campaigns"].find_one({"_id": ObjectId(collaboration_id)})
        if camp:
            business_id = str(camp.get("business_id") or "")

    app_doc = {
        "campaign_id": collaboration_id,
        "influencer_id": user_id,
        "influencer_name": inf_name,
        "influencer_username": inf_username,
        "business_id": business_id or "biz-default",
        "pitch_message": pitch_message,
        "proposed_budget": payload.get("proposed_budget") or payload.get("proposed_price"),
        "deliverables": payload.get("deliverables") or ["1 Reel", "2 Stories"],
        "status": "REQUESTED",
        "canonical_status": "REQUESTED",
        "created_at": now,
        "updated_at": now
    }

    res = await db["campaign_applications"].insert_one(app_doc)
    app_id = str(res.inserted_id)

    # 4. Notify business via real-time WebSocket if business user is connected
    try:
        if business_id and ObjectId.is_valid(business_id):
            b_doc = await db["businesses"].find_one({"_id": ObjectId(business_id)})
            if b_doc and b_doc.get("owner_id"):
                await chat_ws_manager.send_to_user(str(b_doc["owner_id"]), {
                    "event": "collaboration_requested",
                    "application_id": app_id,
                    "campaign_id": collaboration_id,
                    "influencer_name": inf_name,
                    "pitch_message": pitch_message
                })
    except Exception as e:
        pass

    return {
        "success": True,
        "message": "Collaboration application submitted successfully! Status set to REQUESTED.",
        "application_id": app_id,
        "status": "REQUESTED"
    }


# =====================================================================
# 6. PAYOUT ACCOUNT & PORTFOLIO
# =====================================================================

@router.get("/influencer/me/payout-account")
async def get_payout_account(current_user: CurrentUser = Depends(get_current_user)):
    user_id = str(current_user.id)
    db = get_database()
    profile = await db["influencer_profiles"].find_one({"user_id": user_id}) or {}
    payout = profile.get("payout_account")
    return {"success": True, "data": payout}


@router.post("/influencer/me/payout-account")
async def save_payout_account(payload: dict, current_user: CurrentUser = Depends(get_current_user)):
    user_id = str(current_user.id)
    db = get_database()
    now = datetime.now(timezone.utc)

    payout_data = {
        "account_holder_name": payload.get("account_holder_name"),
        "bank_name": payload.get("bank_name"),
        "account_number": payload.get("account_number"),
        "ifsc_code": payload.get("ifsc_code"),
        "upi_id": payload.get("upi_id"),
        "updated_at": now
    }

    await db["influencer_profiles"].update_one(
        {"user_id": user_id},
        {"$set": {"payout_account": payout_data, "updated_at": now}},
        upsert=True
    )

    return {"success": True, "message": "Payout account saved successfully", "data": payout_data}


ALLOWED_PORTFOLIO_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
ALLOWED_PORTFOLIO_VIDEO_EXTS = {".mp4", ".mov", ".webm"}
ALLOWED_PORTFOLIO_EXTS = ALLOWED_PORTFOLIO_IMAGE_EXTS | ALLOWED_PORTFOLIO_VIDEO_EXTS
MAX_PORTFOLIO_IMAGE_BYTES = 10 * 1024 * 1024
MAX_PORTFOLIO_VIDEO_BYTES = 25 * 1024 * 1024


def _normalize_portfolio_entry(item: dict, existing: Optional[dict] = None) -> dict:
    raw_title = item.get("title") if "title" in item else (existing.get("title") if existing else "")
    raw_caption = item.get("caption") if "caption" in item else (existing.get("caption") if existing else "")
    raw_desc = item.get("description") if "description" in item else (existing.get("description") if existing else raw_caption)
    title = sanitize_text(str(raw_title or raw_caption or ""), 150)
    description = sanitize_text(str(raw_desc or ""), 800)
    caption = sanitize_text(str(raw_caption or description or ""), 500)

    raw_url = (
        item.get("url")
        or item.get("media_url")
        or item.get("image_url")
        or item.get("video_url")
        or item.get("link")
    )
    if raw_url is None and existing is not None:
        raw_url = existing.get("url") or existing.get("media_url") or ""
    media_url = sanitize_text(str(raw_url or ""), 1200)
    if media_url and (".." in media_url or "\\" in media_url or not media_url.startswith(("http://", "https://", "/uploads/"))):
        raise HTTPException(status_code=400, detail="Invalid portfolio media URL format.")

    if not title and not media_url:
        raise HTTPException(status_code=400, detail="Portfolio item requires a title or media URL.")

    raw_type = item.get("media_type") or item.get("type") or (existing.get("media_type") or existing.get("type") if existing else "")
    norm_type = sanitize_text(str(raw_type or ""), 40).lower()
    if not norm_type:
        low_url = media_url.lower()
        if any(low_url.endswith(ext) for ext in ALLOWED_PORTFOLIO_VIDEO_EXTS):
            norm_type = "video"
        elif any(low_url.endswith(ext) for ext in ALLOWED_PORTFOLIO_IMAGE_EXTS):
            norm_type = "image"
        else:
            norm_type = "post"

    raw_thumb = item.get("thumbnail_url") if "thumbnail_url" in item else (existing.get("thumbnail_url") if existing else None)
    thumb_url = sanitize_text(str(raw_thumb or ""), 1200) or None
    if not thumb_url and norm_type == "image" and media_url:
        thumb_url = media_url

    now_iso = to_iso(utc_now())
    return {
        "id": str(existing["id"]) if existing and existing.get("id") else str(ObjectId()),
        "title": title or "Work Sample",
        "description": description,
        "caption": caption,
        "category": sanitize_text(str(item.get("category") if "category" in item else (existing.get("category") if existing else "")), 80),
        "url": media_url,
        "media_url": media_url,
        "image_url": media_url if norm_type == "image" else (existing.get("image_url") if existing else None),
        "video_url": media_url if norm_type == "video" else (existing.get("video_url") if existing else None),
        "type": norm_type,
        "media_type": norm_type,
        "platform": sanitize_text(str(item.get("platform") if "platform" in item else (existing.get("platform") if existing else "")), 40),
        "thumbnail_url": thumb_url,
        "created_at": existing.get("created_at") if existing and existing.get("created_at") else now_iso,
        "updated_at": now_iso,
    }


@router.get("/influencer/me/portfolio")
async def get_portfolio_items(current_user: CurrentUser = Depends(require_influencer)):
    user_id = str(current_user.id)
    _, _, profile_doc, _, _ = await _get_or_create_influencer_context(user_id)
    portfolio = profile_doc.get("portfolio") if isinstance(profile_doc.get("portfolio"), list) else []
    return {"success": True, "items": portfolio, "total": len(portfolio)}


@router.post("/influencer/me/portfolio/upload")
async def upload_portfolio_media(
    file: UploadFile = File(...),
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    orig_name = Path(getattr(file, "filename", "") or "portfolio_media").name
    ext = os.path.splitext(orig_name)[1].lower()
    if ext not in ALLOWED_PORTFOLIO_EXTS:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Allowed images: PNG, JPG, WEBP, GIF. Allowed videos: MP4, MOV, WEBM.",
        )

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    is_video = ext in ALLOWED_PORTFOLIO_VIDEO_EXTS
    max_bytes = MAX_PORTFOLIO_VIDEO_BYTES if is_video else MAX_PORTFOLIO_IMAGE_BYTES
    if len(raw_bytes) > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise HTTPException(status_code=400, detail=f"File exceeds {limit_mb} MB size limit.")

    upload_dir = Path("uploads") / "portfolio" / user_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    safe_name = f"{uuid.uuid4().hex}{ext}"
    dest = upload_dir / safe_name
    dest.write_bytes(raw_bytes)

    rel_url = f"/uploads/portfolio/{user_id}/{safe_name}"
    media_type = "video" if is_video else "image"
    return {
        "success": True,
        "url": rel_url,
        "media_url": rel_url,
        "filename": orig_name,
        "mime_type": getattr(file, "content_type", None) or ("video/mp4" if is_video else "image/jpeg"),
        "media_type": media_type,
        "size_bytes": len(raw_bytes),
    }


@router.post("/influencer/me/portfolio")
async def add_portfolio_item(item: dict, current_user: CurrentUser = Depends(require_influencer)):
    user_id = str(current_user.id)
    db, user_doc, profile_doc, ver_info, _ = await _get_or_create_influencer_context(user_id)

    now = utc_now()
    portfolio_entry = _normalize_portfolio_entry(item)

    existing_portfolio = list(profile_doc.get("portfolio") or [])
    new_portfolio = existing_portfolio + [portfolio_entry]
    merged = dict(profile_doc)
    merged["portfolio"] = new_portfolio
    comp = calculate_profile_completion_details(merged, user_doc, ver_info["raw_connections"])

    await db["influencer_profiles"].update_one(
        {"_id": profile_doc["_id"]},
        {
            "$push": {"portfolio": portfolio_entry},
            "$set": {
                "profile_completion": comp["completion_percentage"],
                "completion_percentage": comp["completion_percentage"],
                "updated_at": now,
            },
        },
    )
    await InfluencerDashboardService.record_activity(
        user_id=user_id,
        activity_type="portfolio_updated",
        title="Portfolio Sample Added",
        description=f"Added '{portfolio_entry['title']}' to your creator portfolio.",
        meta={"portfolio_item_id": portfolio_entry["id"], "completion_percentage": comp["completion_percentage"]},
        db=db,
    )
    return {
        "success": True,
        "message": "Portfolio updated",
        "item": portfolio_entry,
        "completion_percentage": comp["completion_percentage"],
    }


@router.put("/influencer/me/portfolio/{item_id}")
@router.patch("/influencer/me/portfolio/{item_id}")
async def update_portfolio_item(item_id: str, item: dict, current_user: CurrentUser = Depends(require_influencer)):
    user_id = str(current_user.id)
    db, user_doc, profile_doc, ver_info, _ = await _get_or_create_influencer_context(user_id)

    existing_portfolio = list(profile_doc.get("portfolio") or [])
    idx = next((i for i, p in enumerate(existing_portfolio) if str(p.get("id") or "") == item_id), -1)
    if idx < 0:
        raise HTTPException(status_code=404, detail="Portfolio item not found")

    updated_entry = _normalize_portfolio_entry(item, existing=existing_portfolio[idx])
    new_portfolio = list(existing_portfolio)
    new_portfolio[idx] = updated_entry

    now = utc_now()
    merged = dict(profile_doc)
    merged["portfolio"] = new_portfolio
    comp = calculate_profile_completion_details(merged, user_doc, ver_info["raw_connections"])

    await db["influencer_profiles"].update_one(
        {"_id": profile_doc["_id"]},
        {
            "$set": {
                "portfolio": new_portfolio,
                "profile_completion": comp["completion_percentage"],
                "completion_percentage": comp["completion_percentage"],
                "updated_at": now,
            }
        },
    )
    await InfluencerDashboardService.record_activity(
        user_id=user_id,
        activity_type="portfolio_updated",
        title="Portfolio Sample Updated",
        description=f"Updated '{updated_entry['title']}' in your creator portfolio.",
        meta={"portfolio_item_id": item_id, "completion_percentage": comp["completion_percentage"]},
        db=db,
    )
    return {
        "success": True,
        "message": "Portfolio item updated",
        "item": updated_entry,
        "completion_percentage": comp["completion_percentage"],
    }


@router.delete("/influencer/me/portfolio/{item_id}")
async def delete_portfolio_item(item_id: str, current_user: CurrentUser = Depends(require_influencer)):
    user_id = str(current_user.id)
    db, user_doc, profile_doc, ver_info, _ = await _get_or_create_influencer_context(user_id)

    existing_portfolio = list(profile_doc.get("portfolio") or [])
    remaining = [p for p in existing_portfolio if str(p.get("id") or "") != item_id]
    if len(remaining) == len(existing_portfolio):
        raise HTTPException(status_code=404, detail="Portfolio item not found")

    now = utc_now()
    merged = dict(profile_doc)
    merged["portfolio"] = remaining
    comp = calculate_profile_completion_details(merged, user_doc, ver_info["raw_connections"])

    await db["influencer_profiles"].update_one(
        {"_id": profile_doc["_id"]},
        {
            "$set": {
                "portfolio": remaining,
                "profile_completion": comp["completion_percentage"],
                "completion_percentage": comp["completion_percentage"],
                "updated_at": now,
            }
        },
    )
    await InfluencerDashboardService.record_activity(
        user_id=user_id,
        activity_type="portfolio_updated",
        title="Portfolio Sample Removed",
        description="Removed an item from your creator portfolio.",
        meta={"portfolio_item_id": item_id, "completion_percentage": comp["completion_percentage"]},
        db=db,
    )
    return {
        "success": True,
        "message": "Portfolio item deleted",
        "completion_percentage": comp["completion_percentage"],
    }


@router.get("/influencer/reviews")
async def get_my_influencer_reviews(current_user: CurrentUser = Depends(require_influencer)):
    from app.services.marketplace_service import MarketplaceService
    res = await MarketplaceService.list_influencer_reviews(str(current_user.id))
    return {"success": True, "data": res}


@router.get("/influencer/analytics")
async def get_influencer_analytics(current_user: CurrentUser = Depends(require_influencer)):
    """Return real analytics for the authenticated influencer (profile/portfolio views, engagement, collaborations, monthly growth)."""
    user_id = str(current_user.id)
    db, _, profile_doc, ver_info, _ = await _get_or_create_influencer_context(user_id)

    stats = await InfluencerDashboardService.compute_statistics(
        user_id=user_id,
        profile_doc=profile_doc,
        db=db,
    )
    portfolio = profile_doc.get("portfolio") if isinstance(profile_doc.get("portfolio"), list) else []
    profile_views = int(profile_doc.get("profile_views") or 0)
    portfolio_views = int(profile_doc.get("portfolio_views") or sum(int(p.get("views") or 0) for p in portfolio if isinstance(p, dict)))

    conns = ver_info.get("raw_connections") or []
    platforms_breakdown = []
    total_followers = 0
    eng_values = []
    for c in conns:
        plat = str(c.get("platform") or "").strip().lower()
        if not plat:
            continue
        fol = int(c.get("followers_count") or c.get("followers") or 0)
        eng = float(c.get("engagement_rate") or 0.0)
        total_followers += fol
        if eng > 0:
            eng_values.append(eng)
        platforms_breakdown.append({
            "platform": plat,
            "username": c.get("username") or c.get("platform_username") or "",
            "followers": fol,
            "engagement_rate": round(eng, 2),
            "connected": bool(c.get("connected")) or str(c.get("status") or "").lower() in {"connected", "verified"},
        })

    if total_followers == 0:
        total_followers = int(profile_doc.get("follower_count") or profile_doc.get("followers") or 0)
    avg_engagement = round(sum(eng_values) / len(eng_values), 2) if eng_values else round(float(profile_doc.get("engagement_rate") or 0.0), 2)

    # Monthly growth over last 12 calendar months + weekly_growth for Last 30 Days
    now = datetime.now(timezone.utc)
    month_buckets = []
    for offset in range(11, -1, -1):
        total_months = (now.year * 12 + (now.month - 1)) - offset
        yr, mo = divmod(total_months, 12)
        m_dt = datetime(yr, mo + 1, 1, tzinfo=timezone.utc)
        month_buckets.append({
            "key": m_dt.strftime("%Y-%m"),
            "month": m_dt.strftime("%b"),
            "label": m_dt.strftime("%b %Y"),
            "collaborations": 0,
            "active_deal_value": 0.0,
            "earnings": 0.0,
            "portfolio_items": 0,
            "followers": total_followers if offset == 0 else 0,
            "engagement": avg_engagement if offset == 0 else 0.0,
        })
    bucket_map = {b["key"]: b for b in month_buckets}

    weekly_buckets = []
    for w_idx in range(3, -1, -1):
        w_end = now - timedelta(days=w_idx * 7)
        w_start = w_end - timedelta(days=7)
        weekly_buckets.append({
            "start": w_start,
            "end": w_end,
            "label": f"Wk {4 - w_idx}",
            "month": w_end.strftime("%d %b"),
            "collaborations": 0,
            "active_deal_value": 0.0,
            "earnings": 0.0,
            "portfolio_items": 0,
            "followers": total_followers if w_idx == 0 else 0,
            "engagement": avg_engagement if w_idx == 0 else 0.0,
        })

    def _as_utc(dt_val: Any) -> Optional[datetime]:
        if isinstance(dt_val, datetime):
            return dt_val if dt_val.tzinfo else dt_val.replace(tzinfo=timezone.utc)
        if isinstance(dt_val, str):
            try:
                parsed = datetime.fromisoformat(dt_val.replace("Z", "+00:00"))
                return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
            except Exception:
                return None
        return None

    active_deal_value_total = 0.0
    for c in stats.get("raw_collabs") or []:
        c_status = str(c.get("status") or "").lower()
        c_val = float(c.get("agreed_price") or c.get("budget") or 0.0)
        if c_status not in {"cancelled", "declined", "rejected"}:
            active_deal_value_total += c_val
        dt = _as_utc(c.get("created_at") or c.get("updated_at"))
        if dt:
            k = dt.strftime("%Y-%m")
            if k in bucket_map:
                bucket_map[k]["collaborations"] += 1
                if c_status not in {"cancelled", "declined", "rejected"}:
                    bucket_map[k]["active_deal_value"] += c_val
                if c_status in {"completed", "paid", "approved"}:
                    bucket_map[k]["earnings"] += c_val
            for wb in weekly_buckets:
                if wb["start"] <= dt <= wb["end"]:
                    wb["collaborations"] += 1
                    if c_status not in {"cancelled", "declined", "rejected"}:
                        wb["active_deal_value"] += c_val
                    if c_status in {"completed", "paid", "approved"}:
                        wb["earnings"] += c_val

    # Populate real earnings from influencer_earnings payouts when recorded
    earn_docs = await db["influencer_earnings"].find(
        {"influencer_id": {"$in": [str(current_user.id)] + ([str(profile_doc["_id"])] if profile_doc.get("_id") else [])}}
    ).to_list(length=500)
    for ed in earn_docs:
        dt = _as_utc(ed.get("paid_at") or ed.get("created_at") or ed.get("updated_at"))
        if dt and str(ed.get("status") or "").lower() in {"paid", "completed", "settled", "credited"}:
            amt = float(ed.get("net_amount") or ed.get("amount") or 0.0)
            k = dt.strftime("%Y-%m")
            if k in bucket_map:
                bucket_map[k]["earnings"] += amt
            for wb in weekly_buckets:
                if wb["start"] <= dt <= wb["end"]:
                    wb["earnings"] += amt

    for p in portfolio:
        if isinstance(p, dict) and p.get("created_at"):
            k = str(p["created_at"])[:7]
            if k in bucket_map:
                bucket_map[k]["portfolio_items"] += 1
            p_dt = _as_utc(p.get("created_at"))
            if p_dt:
                for wb in weekly_buckets:
                    if wb["start"] <= p_dt <= wb["end"]:
                        wb["portfolio_items"] += 1

    weekly_clean = [
        {k: v for k, v in wb.items() if k not in {"start", "end"}}
        for wb in weekly_buckets
    ]
    comp_pct = calculate_profile_completion_details(profile_doc, None, conns).get("completion_percentage", 0)

    return {
        "success": True,
        "data": {
            "profile_views": profile_views,
            "portfolio_views": portfolio_views,
            "portfolio_count": len(portfolio),
            "social_engagement": {
                "total_followers": total_followers,
                "engagement_rate": avg_engagement,
                "connected_platforms_count": len([p for p in platforms_breakdown if p["connected"]]),
                "platforms": platforms_breakdown,
            },
            "audience_insights": {
                "location": profile_doc.get("location") or "",
                "niches": profile_doc.get("niches") or [],
                "has_verified_metrics": bool(total_followers > 0 or avg_engagement > 0),
                "verification_status": ver_info.get("verification_status", "UNVERIFIED"),
                "completion_percentage": comp_pct,
                "average_rating": float(profile_doc.get("average_rating") or 0.0),
                "total_reviews": int(profile_doc.get("total_reviews") or 0),
            },
            "collaboration_performance": {
                "active_collaborations": stats.get("active_collaborations", 0),
                "completed_collaborations": stats.get("completed_collaborations", 0),
                "collaboration_requests": stats.get("collaboration_requests", 0),
                "total_earnings": stats.get("total_earnings", 0.0),
                "pending_payouts": stats.get("pending_payouts", 0.0),
                "active_deal_value": active_deal_value_total,
            },
            "monthly_growth": month_buckets,
            "weekly_growth": weekly_clean,
        },
    }


# =====================================================================
# 8. RECOMMENDED BUSINESSES, SAVED BUSINESSES, ACTIVITY & NOTIFICATIONS
# =====================================================================

@router.get("/influencer/recommended-businesses")
async def get_recommended_businesses(
    category: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    location: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(12, ge=1, le=50),
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    db = get_database()
    profile_doc = await db["influencer_profiles"].find_one({"user_id": user_id}) or {}
    niches = sanitize_string_list(profile_doc.get("niches"), max_items=10)
    if not niches and profile_doc.get("primary_niche"):
        niches = [str(profile_doc["primary_niche"])]

    res = await InfluencerDashboardService.list_recommended_businesses(
        user_id=user_id,
        category=category,
        search=search,
        location=location,
        page=page,
        limit=limit,
        creator_niches=niches,
        db=db,
    )
    return {"success": True, **res, "data": res}


@router.get("/influencer/saved-businesses")
async def get_saved_businesses(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=50),
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    res = await InfluencerDashboardService.list_saved_businesses(
        user_id=user_id,
        page=page,
        limit=limit,
    )
    return {"success": True, **res, "data": res}


@router.get("/influencer/saved-businesses/{business_id}/status")
async def get_saved_business_status(
    business_id: str,
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    res = await InfluencerDashboardService.check_business_saved(
        user_id=user_id,
        business_id=business_id,
    )
    return {"success": True, **res, "data": res}


@router.post("/influencer/saved-businesses")
async def save_business_body(
    payload: SaveBusinessRequest,
    current_user: CurrentUser = Depends(require_influencer),
):
    if not payload.business_id:
        raise HTTPException(status_code=400, detail="business_id is required")
    user_id = str(current_user.id)
    res = await InfluencerDashboardService.save_business(
        user_id=user_id,
        business_id=payload.business_id,
        notes=payload.notes,
    )
    return {"success": True, **res, "data": res}


@router.post("/influencer/saved-businesses/{business_id}")
async def save_business_by_id(
    business_id: str,
    payload: Optional[SaveBusinessRequest] = Body(default=None),
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    notes = payload.notes if payload else None
    res = await InfluencerDashboardService.save_business(
        user_id=user_id,
        business_id=business_id,
        notes=notes,
    )
    return {"success": True, **res, "data": res}


@router.delete("/influencer/saved-businesses/{business_id}")
async def remove_saved_business(
    business_id: str,
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    res = await InfluencerDashboardService.remove_saved_business(
        user_id=user_id,
        business_id=business_id,
    )
    return {"success": True, **res, "data": res}


@router.get("/influencer/activity", response_model=ActivityListResponse)
async def get_recent_activities(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=50),
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    db = get_database()
    profile_doc = await db["influencer_profiles"].find_one({"user_id": user_id})
    res = await InfluencerDashboardService.list_recent_activities(
        user_id=user_id,
        page=page,
        limit=limit,
        profile_doc=profile_doc,
        db=db,
    )
    return ActivityListResponse(
        success=True,
        items=[RecentActivityItem(**item) for item in res["items"]],
        total=res["total"],
        page=res["page"],
        limit=res["limit"],
        has_more=res["has_more"],
    )


@router.get("/influencer/notifications", response_model=NotificationListResponse)
async def get_influencer_notifications(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=50),
    unread_only: bool = Query(False),
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    res = await InfluencerDashboardService.list_notifications(
        user_id=user_id,
        page=page,
        limit=limit,
        unread_only=unread_only,
    )
    return NotificationListResponse(success=True, **res)


@router.get("/influencer/notifications/unread-count")
async def get_influencer_unread_notifications_count(
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    unread_count = await InfluencerDashboardService.get_unread_notification_count(user_id)
    return {"success": True, "unread_count": unread_count, "data": {"unread_count": unread_count}}


@router.post("/influencer/notifications/read-all")
@router.patch("/influencer/notifications/read-all")
async def mark_all_influencer_notifications_read(
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    res = await InfluencerDashboardService.mark_all_notifications_read(user_id)
    return {"success": True, **res, "data": res}


@router.get("/influencer/notifications/{notification_id}")
async def get_influencer_notification_detail(
    notification_id: str,
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    notif = await InfluencerDashboardService.get_notification_detail(
        user_id=user_id,
        notification_id=notification_id,
    )
    return {"success": True, "notification": notif, "data": notif}


@router.patch("/influencer/notifications/{notification_id}/read")
@router.post("/influencer/notifications/{notification_id}/read")
async def mark_influencer_notification_read(
    notification_id: str,
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    res = await InfluencerDashboardService.mark_notification_read(
        user_id=user_id,
        notification_id=notification_id,
    )
    return {"success": True, **res, "data": res}


class AIStudioGenerateRequest(BaseModel):
    topic: str = Field(..., min_length=2, max_length=500)
    niche: Optional[str] = "Lifestyle"
    tool: Optional[str] = "hooks"
    content_type: Optional[str] = "reel"
    language: Optional[str] = "English"


class AIStudioVisualRequest(BaseModel):
    topic: str = Field(..., min_length=2, max_length=500)
    niche: Optional[str] = "Lifestyle"
    card_type: Optional[str] = "Instagram Post"
    history_id: Optional[str] = None
    card_key: Optional[str] = None


@router.get("/influencer/ai-studio/history")
async def list_creator_ai_studio_history(
    limit: int = Query(10, ge=1, le=25),
    current_user: CurrentUser = Depends(require_influencer),
):
    """Returns recent saved AI Content Studio generations for the signed-in creator."""
    db = get_database()
    uid = str(current_user.id)
    docs = await db["influencer_ai_studio_outputs"].find(
        {"user_id": uid}
    ).sort("created_at", -1).limit(limit).to_list(length=limit)

    items = []
    for d in docs:
        items.append({
            "id": str(d["_id"]),
            "topic": d.get("topic") or "",
            "niche": d.get("niche") or "Lifestyle",
            "tool": d.get("tool") or "hooks",
            "content_type": d.get("content_type") or "reel",
            "language": d.get("language") or "English",
            "data": d.get("data") or {},
            "created_at": to_iso(d.get("created_at")),
        })
    return {"success": True, "data": items}


@router.get("/influencer/ai-studio/recommendation")
async def get_creator_ai_studio_recommendation(
    niche: Optional[str] = Query(None),
    language: Optional[str] = Query("Hinglish"),
    content_type: Optional[str] = Query("reel"),
    exclude: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_influencer),
):
    """Generates a fresh, non-repeating AI content plan recommendation tailored to the creator's profile and past history."""
    import random
    from app.ai.factory import AIProviderFactory

    db = get_database()
    uid = str(current_user.id)
    prof = await db["influencer_profiles"].find_one({"user_id": uid}) or {}
    recent_docs = await db["influencer_ai_studio_outputs"].find(
        {"user_id": uid},
        {"topic": 1},
    ).sort("created_at", -1).limit(12).to_list(length=12)

    recent_topics = [str(d.get("topic") or "").strip() for d in recent_docs if d.get("topic")]
    if exclude:
        recent_topics.extend([t.strip() for t in exclude.split("|") if t.strip()])
    avoid_list = list(dict.fromkeys(recent_topics))[:12]

    chosen_niche = (niche or prof.get("primary_niche") or prof.get("category") or "Lifestyle").strip()
    chosen_lang = (language or "Hinglish").strip()
    chosen_type = (content_type or "reel").strip()
    followers = int(prof.get("follower_count") or prof.get("followers") or 0)
    eng_rate = float(prof.get("engagement_rate") or 0.0)
    seed_angle = random.choice([
        "myth-buster comparison",
        "budget challenge or dupe test",
        "behind-the-scenes 3-step transformation",
        "creator secret & mistake fix",
        "7-day experiment result",
        "trending audio storytime + brand integration",
        "POV problem-solution hook",
    ])

    ai = AIProviderFactory.get_provider(preferred="openai", tier="fast")
    prompt = f"""Suggest ONE brand-new, high-performing social media content plan for an Indian creator so they never get stale repeated ideas.
- Niche / Tone: {chosen_niche}
- Preferred Language: {chosen_lang}
- Preferred Format Focus: {chosen_type}
- Creative Angle Seed: {seed_angle}
- Creator Context: {followers} followers, {eng_rate}% engagement
- DO NOT repeat or closely paraphrase any of these already-used topics: {avoid_list}

Return STRICT JSON:
{{
  "topic": "fresh, specific, actionable content topic (5 to 12 words)",
  "reason": "1 crisp sentence explaining why this angle converts well right now",
  "tool": "hooks" | "scripts" | "captions" | "pitches",
  "content_type": "reel" | "post" | "pitch" | "ideas",
  "language": "{chosen_lang}",
  "format_label": "short label like '30s Reel Script · {chosen_lang}'",
  "peak_window": "realistic IST posting window e.g. '7:30 PM – 9:30 PM IST'"
}}"""

    rec_data = None
    try:
        res = await ai.generate_json(prompt=prompt, temperature=0.9, max_tokens=300)
        if isinstance(res, dict) and not res.get("error") and res.get("topic"):
            rec_data = res
    except Exception as rec_err:
        logger.warning(f"AI Studio recommendation fallback for {uid}: {rec_err}")

    if not rec_data:
        fallback_topics = [
            f"{chosen_niche.split(' ')[0]} 3-Minute Mistake Fix + Better Routine",
            f"Honest {chosen_niche.split(' ')[0]} Under ₹499 vs Luxury Test",
            f"3 Secrets Brands Look For in {chosen_niche.split(' ')[0]} Creators",
            f"My Real 7-Day {chosen_niche.split(' ')[0]} Challenge Results",
        ]
        avail = [t for t in fallback_topics if t not in avoid_list] or fallback_topics
        pick = random.choice(avail)
        rec_data = {
            "topic": pick,
            "reason": f"Fresh {seed_angle} tailored for your {chosen_niche} audience.",
            "tool": "scripts",
            "content_type": chosen_type if chosen_type in {"reel", "post", "pitch", "ideas"} else "reel",
            "language": chosen_lang,
            "format_label": f"30s Reel Script · {chosen_lang}",
            "peak_window": "7:00 PM – 9:30 PM IST",
        }

    tool_val = str(rec_data.get("tool") or "scripts").lower()
    if tool_val not in {"hooks", "scripts", "captions", "pitches"}:
        tool_val = "scripts"
    ctype_val = str(rec_data.get("content_type") or chosen_type or "reel").lower()
    if ctype_val not in {"reel", "post", "pitch", "ideas"}:
        ctype_val = "reel"

    return {
        "success": True,
        "data": {
            "topic": str(rec_data.get("topic") or "").strip(),
            "reason": str(rec_data.get("reason") or "").strip(),
            "tool": tool_val,
            "content_type": ctype_val,
            "language": chosen_lang,
            "format_label": str(rec_data.get("format_label") or f"30s Reel Script · {chosen_lang}"),
            "peak_window": str(rec_data.get("peak_window") or "7:00 PM – 9:30 PM IST"),
        },
    }


@router.post("/influencer/ai-studio/generate")
async def generate_creator_ai_studio_content(
    payload: AIStudioGenerateRequest,
    current_user: CurrentUser = Depends(require_influencer),
):
    """Generates tailored Reel Scripts, Instagram Posts, Brand Pitches, and Content Ideas for an influencer and saves history."""
    from app.ai.factory import AIProviderFactory

    db = get_database()
    uid = str(current_user.id)
    prof = await db["influencer_profiles"].find_one({"user_id": uid}) or {}
    creator_name = prof.get("full_name") or prof.get("name") or getattr(current_user, "fullName", None) or getattr(current_user, "name", None) or "Creator"
    handle = (prof.get("username") or "creator").lstrip("@")
    followers = int(prof.get("follower_count") or prof.get("followers") or 0)
    eng_rate = float(prof.get("engagement_rate") or 0.0)
    lang = (payload.language or "English").strip()

    ai = AIProviderFactory.get_provider(preferred="openai", tier="fast")
    prompt = f"""Generate 4 original, creator-ready social media marketing assets for Indian creator {creator_name} (@{handle}) in STRICT JSON format.
- Topic: {payload.topic}
- Creator Niche & Tone: {payload.niche}
- Focus Tool: {payload.tool} ({payload.content_type})
- Output Language Style: {lang} (if Hinglish, write crisp natural Roman-script Hinglish used on Indian Instagram; if Hindi, write natural Devanagari Hindi; if English, write crisp modern English)
- Creator Reach Context: {followers} followers, {eng_rate}% engagement

Return STRICT JSON matching this schema:
{{
  "reel_script": {{
    "title": "short punchy title (max 55 chars)",
    "description": "1-sentence teaser describing the hook & angle",
    "tags": ["#tag1", "#tag2", "#tag3", "#tag4"],
    "duration": "0:30",
    "acts": [
      {{"label": "Hook (Scroll Stopper)", "time": "0:00 - 0:04", "line": "spoken opening line + visual cue"}},
      {{"label": "Value / Demo", "time": "0:04 - 0:22", "line": "3 clear value points or steps"}},
      {{"label": "Call To Action", "time": "0:22 - 0:30", "line": "engagement CTA & follow prompt"}}
    ],
    "fullContent": "complete formatted 30-second shooting script with cues, dialogue, and CTA"
  }},
  "instagram_post": {{
    "title": "short punchy post title",
    "description": "1-sentence caption preview",
    "tags": ["#tag1", "#tag2", "#tag3", "#tag4"],
    "fullContent": "complete publish-ready caption with hook line, body, question CTA, and hashtags"
  }},
  "brand_pitch": {{
    "title": "Collab Proposal - {payload.topic[:36]}",
    "description": "1-sentence pitch angle summary",
    "tags": ["#BrandCollab", "#Sponsorship"],
    "fullContent": "complete brand pitch email/DM with Subject line, creator metrics ({followers} followers, {eng_rate}% engagement), creative concept, deliverables, and sign-off by {creator_name}"
  }},
  "content_idea": {{
    "title": "5 Content Angles for {payload.topic[:30]}",
    "description": "1-sentence overview of carousel and short-form video hooks",
    "tags": ["#ContentPlan", "#ViralHooks"],
    "fullContent": "5 numbered actionable content ideas with format (Reel/Carousel), hook, and visual tip"
  }}
}}"""

    generated_data: Optional[Dict[str, Any]] = None
    try:
        res = await ai.generate_json(prompt=prompt, temperature=0.75, max_tokens=1600)
        if isinstance(res, dict) and not res.get("error") and any(
            k in res for k in ("reel_script", "instagram_post", "brand_pitch", "content_idea")
        ):
            generated_data = res
    except Exception as exc:
        logger.warning(f"AI Studio provider fallback for {uid}: {exc}")

    topic = payload.topic.strip()
    niche_tag = (payload.niche or "Creator").split(" ")[0].replace("&", "").strip() or "Creator"
    if not generated_data:
        generated_data = {
            "reel_script": {
                "title": f"{topic[:38]} in 30 Seconds!",
                "description": f"High-retention hook & 3-step breakdown for {niche_tag}.",
                "tags": [f"#{niche_tag}", "#ReelsIndia", "#CreatorTips"],
                "duration": "0:30",
                "acts": [
                    {"label": "Hook (Scroll Stopper)", "time": "0:00 - 0:04", "line": f"Stop scrolling if you care about {topic}!"},
                    {"label": "Value / Demo", "time": "0:04 - 0:22", "line": f"Break down 3 actionable secrets for {topic} with close-up B-roll."},
                    {"label": "Call To Action", "time": "0:22 - 0:30", "line": f"Save this reel and follow @{handle} for part 2!"},
                ],
                "fullContent": f"[0:00-0:04] HOOK: Stop scrolling if you're trying {topic}!\n[0:05-0:22] VALUE: Show your 3 real-world tips step by step with dynamic cuts.\n[0:23-0:30] CTA: Save this reel & follow @{handle} for more!",
            },
            "instagram_post": {
                "title": f"{topic[:42]} ✨",
                "description": "Save-worthy caption & niche hashtag set.",
                "tags": [f"#{niche_tag}", "#DailyRoutine", "#CreatorCommunity"],
                "fullContent": f"{topic} ✨\n\nHere is my honest breakdown after testing what actually works in {payload.niche}.\n\nDrop a comment if you want part 2!\n#{niche_tag} #CreatorTips #IndiaCreators",
            },
            "brand_pitch": {
                "title": f"Collab Proposal – {topic[:34]}",
                "description": f"Personalized brand partnership outreach by {creator_name}.",
                "tags": ["#BrandCollab", "#CreatorPartnership"],
                "fullContent": f"Subject: Partnership Concept: {topic} x {creator_name}\n\nHi Partnerships Team,\n\nI would love to collaborate on a campaign around {topic} tailored for my {niche_tag} audience (@{handle}).\n\nHappy to share deliverables and availability!\nBest,\n{creator_name}",
            },
            "content_idea": {
                "title": f"5 Content Angles for {topic[:30]}",
                "description": "Carousel & short-form video hooks ready to shoot.",
                "tags": ["#ContentIdeas", "#ReelsStrategy"],
                "fullContent": f"1. Common myths about {topic}\n2. Beginner vs Pro checklist\n3. Behind-the-scenes setup\n4. 60-second honest review\n5. Q&A from follower comments",
            },
        }

    now = utc_now()

    # Automatically generate tailored AI cover visuals for all 4 cards in parallel based on each generated script
    if hasattr(ai, "generate_image"):
        import asyncio
        card_specs = [
            ("reel_script", "Vertical 9:16 lifestyle/reel video cover scene"),
            ("instagram_post", "Editorial Instagram post photography"),
            ("brand_pitch", "Sleek brand collaboration moodboard aesthetic"),
            ("content_idea", "Vibrant creator flatlay / studio production visual"),
        ]

        async def _safe_card_visual(ckey: str, style_hint: str):
            card_obj = generated_data.get(ckey) if isinstance(generated_data.get(ckey), dict) else {}
            if card_obj.get("image"):
                return ckey, card_obj["image"]
            card_title = str(card_obj.get("title") or topic)
            card_desc = str(card_obj.get("description") or "")
            prompt_text = (
                f"{style_hint} matching this concept: {card_title}. {card_desc}. "
                f"Topic: {topic}. Niche: {payload.niche}. Ultra-clean aesthetic photography, natural lighting, zero text, no words, no watermarks."
            )
            try:
                url = await asyncio.wait_for(
                    _render_and_save_studio_visual(ai=ai, uid=uid, prompt=prompt_text),
                    timeout=45.0,
                )
                return ckey, url
            except Exception as vis_err:
                logger.warning(f"AI Studio auto-visual skipped for {ckey}: {vis_err}")
                return ckey, None

        vis_results = await asyncio.gather(
            *(_safe_card_visual(ckey, hint) for ckey, hint in card_specs),
            return_exceptions=True,
        )
        for item in vis_results:
            if isinstance(item, tuple) and len(item) == 2 and item[1]:
                ckey, img_url = item
                if isinstance(generated_data.get(ckey), dict):
                    generated_data[ckey]["image"] = img_url

    history_doc = {
        "user_id": uid,
        "topic": topic,
        "niche": payload.niche or "Lifestyle",
        "tool": payload.tool or "hooks",
        "content_type": payload.content_type or "reel",
        "language": lang,
        "data": generated_data,
        "created_at": now,
    }
    insert_res = await db["influencer_ai_studio_outputs"].insert_one(history_doc)
    history_id = str(insert_res.inserted_id)

    return {
        "success": True,
        "history_id": history_id,
        "created_at": to_iso(now),
        "data": generated_data,
    }


async def _render_and_save_studio_visual(ai: Any, uid: str, prompt: str) -> Optional[str]:
    """Generate a single AI Studio card image and persist it locally under uploads/ai_studio."""
    import base64

    model_name = str(getattr(ai, "image_model", "") or "").lower()
    fast_quality = "low" if "gpt-image" in model_name else "standard"
    img_res = await ai.generate_image(prompt=prompt, size="1024x1024", quality=fast_quality, n=1)
    saved_url = img_res.get("url") or img_res.get("image_url")
    b64_data = img_res.get("b64_json")
    if not saved_url and b64_data:
        save_dir = Path("uploads") / "ai_studio"
        save_dir.mkdir(parents=True, exist_ok=True)
        fname = f"studio_{uid[:8]}_{uuid.uuid4().hex[:10]}.png"
        with open(save_dir / fname, "wb") as f:
            f.write(base64.b64decode(b64_data))
        saved_url = f"/uploads/ai_studio/{fname}"
    return saved_url


@router.post("/influencer/ai-studio/generate-visual")
async def generate_creator_ai_studio_visual(
    payload: AIStudioVisualRequest,
    current_user: CurrentUser = Depends(require_influencer),
):
    """Generates a custom AI cover visual for an AI Studio card and persists it on the saved generation."""
    from app.ai.factory import AIProviderFactory

    db = get_database()
    uid = str(current_user.id)
    ai = AIProviderFactory.get_provider(preferred="openai", tier="fast")
    if not hasattr(ai, "generate_image"):
        raise HTTPException(status_code=501, detail="Image generation provider unavailable.")

    img_prompt = (
        f"Clean, high-aesthetic vertical social media cover visual for {payload.card_type}: {payload.topic}. "
        f"Style: {payload.niche}. Modern editorial photography, vibrant lighting, zero text overlays, no watermarks."
    )
    try:
        saved_url = await _render_and_save_studio_visual(ai=ai, uid=uid, prompt=img_prompt)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Visual generation failed: {exc}")

    if not saved_url:
        raise HTTPException(status_code=502, detail="Could not retrieve generated image.")

    if payload.history_id and ObjectId.is_valid(payload.history_id) and payload.card_key in {
        "reel_script", "instagram_post", "brand_pitch", "content_idea"
    }:
        await db["influencer_ai_studio_outputs"].update_one(
            {"_id": ObjectId(payload.history_id), "user_id": uid},
            {"$set": {f"data.{payload.card_key}.image": saved_url}},
        )

    return {"success": True, "image_url": saved_url}
