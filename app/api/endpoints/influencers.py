from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from typing import Optional, List
from app.core.security import get_current_user, require_businessman
from app.core.database import get_database
from app.services.influencer_service import InfluencerService
from app.services.business_service import BusinessService
from app.services.marketplace_service import MarketplaceService

router = APIRouter(prefix="/influencers", tags=["Influencers"])

@router.get("/discover")
async def discover_influencers(
    search: Optional[str] = None,
    niche: Optional[str] = None,
    category: Optional[str] = None,
    min_followers: Optional[int] = Query(None, ge=0),
    max_followers: Optional[int] = Query(None, ge=0),
    min_engagement: Optional[float] = Query(None, ge=0, le=100),
    location: Optional[str] = None,
    platform: Optional[str] = None,
    verification_status: Optional[str] = None,
    is_verified: Optional[bool] = None,
    sort_by: Optional[str] = Query("completion"),
    page: int = Query(1, ge=1),
    limit: int = Query(12, ge=1, le=50),
    current_user = Depends(require_businessman)
):
    business = await BusinessService.get_business_by_owner(str(current_user.id))
    if not business:
        return {
            "success": True,
            "data": [],
            "items": [],
            "pagination": {"page": page, "limit": limit, "total": 0, "total_pages": 1, "has_more": False},
        }

    result = await MarketplaceService.discover_influencers(
        business_user_id=str(current_user.id),
        search=search,
        niche=niche or category,
        location=location,
        verification_status=verification_status,
        is_verified=is_verified,
        platform=platform,
        min_followers=min_followers,
        max_followers=max_followers,
        min_engagement=min_engagement,
        sort_by=sort_by,
        page=page,
        limit=limit,
    )
    return {
        "success": True,
        "data": result["items"],
        "items": result["items"],
        "pagination": result["pagination"],
    }

class InfluencerCreate(BaseModel):
    name: str
    platform: str = "Instagram"
    niche: str = ""
    followers_count: int = 0
    engagement_rate: float = 0.0
    contact_email: str = ""

@router.post("/add")
async def add_influencer(req: InfluencerCreate, current_user = Depends(get_current_user)):
    db = get_database()
    
    # Check if business user
    business = await BusinessService.get_business_by_owner(str(current_user.id))
    if not business:
        raise HTTPException(status_code=400, detail="Only businesses can manually add influencers")
        
    doc = {
        "username": req.name,
        "name": req.name,
        "category": req.niche,
        "follower_count": req.followers_count,
        "engagement_rate": req.engagement_rate,
        "email": req.contact_email,
        "platform": req.platform,
        "source": "manual",
        "added_by": str(business.id)
    }
    
    # Map platform string to appropriate URL field for discovery filtering
    platform_key = req.platform.lower()
    if platform_key == "instagram":
        doc["instagram_url"] = f"https://instagram.com/{req.name}"
    elif platform_key == "youtube":
        doc["youtube_url"] = f"https://youtube.com/@{req.name}"
    elif platform_key == "tiktok":
        doc["tiktok_url"] = f"https://tiktok.com/@{req.name}"
    elif platform_key == "facebook":
        doc["facebook_url"] = f"https://facebook.com/{req.name}"
    else:
        doc[f"{platform_key}_url"] = f"https://{platform_key}.com/{req.name}"
        
    res = await db["influencer_profiles"].insert_one(doc)
    doc["id"] = str(res.inserted_id)
    doc["user_id"] = str(res.inserted_id)
    
    # Update the document to ensure user_id is the same as _id for legacy lookups
    await db["influencer_profiles"].update_one(
        {"_id": res.inserted_id},
        {"$set": {"user_id": doc["user_id"]}}
    )
    
    doc.pop("_id", None)
    
    # Match the frontend expectation struct
    return {
        "success": True, 
        "data": {
            "id": doc["id"],
            "name": doc["name"],
            "platform": doc["platform"],
            "niche": doc["category"],
            "followers_count": doc["follower_count"],
            "engagement_rate": doc["engagement_rate"],
            "contact_email": doc.get("email", "")
        }
    }

@router.delete("/{influencer_id}")
async def delete_influencer(influencer_id: str, current_user = Depends(get_current_user)):
    db = get_database()
    
    # Check if business user
    business = await BusinessService.get_business_by_owner(str(current_user.id))
    if not business:
        raise HTTPException(status_code=400, detail="Only businesses can delete influencers")
        
    from bson import ObjectId
    if not ObjectId.is_valid(influencer_id):
        raise HTTPException(status_code=400, detail="Invalid influencer ID")
        
    # Enforce ownership: businesses may only delete manual profiles they created
    profile_doc = await db["influencer_profiles"].find_one({"_id": ObjectId(influencer_id)})
    if not profile_doc:
        profile_doc = await db["influencer_profiles"].find_one({"user_id": influencer_id})
    if not profile_doc:
        raise HTTPException(status_code=404, detail="Influencer not found")
    if str(profile_doc.get("added_by") or "") != str(business.id) and str(profile_doc.get("user_id") or "") != str(current_user.id):
        raise HTTPException(status_code=403, detail="Not authorized to delete this influencer profile")

    result = await db["influencer_profiles"].delete_one({"_id": profile_doc["_id"]})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Influencer not found")
            
    return {"success": True, "message": "Influencer deleted successfully"}


class PitchRequest(BaseModel):
    style: str = "Professional"

@router.post("/{influencer_id}/generate-pitch")
async def generate_pitch(influencer_id: str, req: PitchRequest, current_user = Depends(get_current_user)):
    try:
        business = await BusinessService.get_business_by_owner(str(current_user.id))
        b_id = str(business.id) if business else None
        if not b_id:
             raise Exception("No business profile found.")
        
        pitch = await InfluencerService.generate_pitch(b_id, influencer_id, str(current_user.id), req.style)
        return {"success": True, "pitch": pitch}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/{influencer_id}/shortlist")
async def toggle_shortlist(influencer_id: str, current_user = Depends(get_current_user)):
    business = await BusinessService.get_business_by_owner(str(current_user.id))
    if not business:
        raise HTTPException(status_code=400, detail="No business profile found")
        
    result = await InfluencerService.toggle_shortlist(str(business.id), influencer_id)
    return {"success": True, "data": result}

@router.get("/shortlist")
async def get_shortlist(current_user = Depends(get_current_user)):
    business = await BusinessService.get_business_by_owner(str(current_user.id))
    if not business:
        return {"success": True, "data": []}
        
    shortlist = await InfluencerService.get_shortlist(str(business.id))
    return {"success": True, "data": shortlist}

class CampaignCreate(BaseModel):
    influencer_id: str
    message: str
    budget: float = 0
    deliverables: Optional[List[str]] = None

@router.post("/campaigns")
async def create_campaign(req: CampaignCreate, current_user = Depends(get_current_user)):
    business = await BusinessService.get_business_by_owner(str(current_user.id))
    if not business:
        raise HTTPException(status_code=400, detail="No business profile found")
        
    campaign = await InfluencerService.create_campaign(
        str(business.id), 
        req.influencer_id, 
        req.message, 
        req.budget,
        req.deliverables
    )
    return {"success": True, "data": campaign}
    
@router.get("/campaigns")
async def get_campaigns(current_user = Depends(get_current_user)):
    business = await BusinessService.get_business_by_owner(str(current_user.id))
    if not business:
        return {"success": True, "data": []}
        
    campaigns = await InfluencerService.get_campaigns(str(business.id))
    return {"success": True, "data": campaigns}

async def _get_campaign_metrics(db, campaign_id: str, current_user) -> tuple[dict, float, int, int]:
    """Validate campaign ID, verify business ownership, and aggregate campaign stats."""
    from bson import ObjectId

    if not ObjectId.is_valid(campaign_id):
        raise HTTPException(status_code=400, detail="Invalid campaign ID format")

    business = await BusinessService.get_business_by_owner(str(current_user.id))
    if not business:
        raise HTTPException(status_code=400, detail="No business profile found")

    campaign = await db["influencer_campaigns"].find_one({
        "_id": ObjectId(campaign_id),
        "business_id": str(business.id),
    })
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")

    collabs = await db["collaborations"].find({"campaign_id": campaign_id}).to_list(length=100)
    total_spent = sum((c.get("agreed_price") or 0) for c in collabs if c.get("status") not in ["cancelled"])
    influencer_ids = {
        str(c.get("influencer_id") or c.get("influencerId"))
        for c in collabs
        if c.get("influencer_id") or c.get("influencerId")
    }
    content_published = await db["content_submissions"].count_documents({
        "collaboration_id": {"$in": [str(c["_id"]) for c in collabs]},
        "status": {"$regex": "^published$", "$options": "i"},
    })
    return campaign, total_spent, len(influencer_ids), content_published


@router.get("/campaigns/{campaign_id}/dashboard")
async def get_campaign_dashboard(campaign_id: str, current_user=Depends(get_current_user)):
    db = get_database()
    campaign, total_spent, influencer_count, content = await _get_campaign_metrics(db, campaign_id, current_user)

    dashboard = {
        "campaign_name": campaign.get("name", "Campaign Overview"),
        "budget": campaign.get("budget", 0),
        "spent": total_spent,
        "influencers": influencer_count,
        "content_published": content,
        "reach": "Awaiting data",
        "engagement": "Awaiting data",
        "clicks": "Awaiting data",
        "roi": "Awaiting data",
    }
    return {"success": True, "data": dashboard}


@router.get("/campaigns/{campaign_id}/insights")
async def get_campaign_insights(campaign_id: str, current_user=Depends(get_current_user)):
    db = get_database()
    campaign, total_spent, influencer_count, content_published = await _get_campaign_metrics(db, campaign_id, current_user)

    if content_published == 0:
        return {
            "success": True,
            "data": {
                "insights": "Not enough data. Content must be published to generate insights.",
                "recommendations": "Continue tracking the campaign until content goes live.",
            },
        }

    prompt = f"""
    Analyze the following influencer campaign data and provide insights:
    Campaign Name: {campaign.get('name', 'N/A')}
    Budget: ${campaign.get('budget', 0)}
    Spent: ${total_spent}
    Influencers engaged: {influencer_count}
    Content published: {content_published}
    Reach/Engagement: Awaiting live data (Assume baseline micro-influencer performance for now)

    Provide two short paragraphs:
    1. What worked (Insights based on spent vs published ratio).
    2. Recommendations for the future.

    Format as JSON with keys 'insights' and 'recommendations'.
    """

    try:
        import json
        from app.ai.factory import AIProviderFactory

        ai = AIProviderFactory.get_provider()
        result = await ai.generate_text(prompt, system_prompt="You are a data-driven marketing analyst.", is_json=True)
        text_result = result.get("text", "{}")
        if text_result.startswith("```json"):
            text_result = text_result.split("```json")[1].split("```")[0].strip()
        elif text_result.startswith("```"):
            text_result = text_result.split("```")[1].strip()

        parsed = json.loads(text_result)
        return {"success": True, "data": parsed}
    except Exception:
        return {
            "success": True,
            "data": {
                "insights": "Basic campaign metrics indicate content is being published successfully.",
                "recommendations": "Wait for detailed reach metrics to analyze further.",
            },
        }


@router.get("/locations/search")
async def search_locations(
    text: str = Query(..., min_length=1, description="City or location search text"),
    current_user=Depends(get_current_user),
):
    import os
    import httpx
    from app.core.config import settings

    query_text = text.strip()
    if not query_text:
        return {"success": True, "data": {"features": [], "suggestions": []}}

    api_key = os.getenv("GEOAPIFY_API_KEY", "") or getattr(settings, "GEOAPIFY_API_KEY", "")

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            if api_key:
                response = await client.get(
                    "https://api.geoapify.com/v1/geocode/search",
                    params={"text": query_text, "apiKey": api_key},
                )
                response.raise_for_status()
                return {"success": True, "data": response.json()}

            # Fallback to OpenStreetMap Nominatim when GEOAPIFY_API_KEY is not configured
            response = await client.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": query_text, "format": "json", "limit": 5, "addressdetails": 1},
                headers={"User-Agent": "DhandaGrow/1.0"},
            )
            response.raise_for_status()
            places = response.json() or []
            features = []
            suggestions = []
            for p in places:
                addr = p.get("address") or {}
                formatted = p.get("display_name", "")
                city = addr.get("city") or addr.get("town") or addr.get("village") or addr.get("state_district") or ""
                country = addr.get("country", "")
                features.append({
                    "type": "Feature",
                    "properties": {
                        "formatted": formatted,
                        "city": city,
                        "state": addr.get("state", ""),
                        "country": country,
                        "place_id": str(p.get("place_id", "")),
                    },
                    "geometry": {
                        "type": "Point",
                        "coordinates": [float(p.get("lon", 0)), float(p.get("lat", 0))],
                    },
                })
                if formatted:
                    suggestions.append(formatted)
            return {"success": True, "data": {"features": features, "suggestions": suggestions}}
    except Exception:
        return {"success": True, "data": {"features": [], "suggestions": []}}


@router.get("/{influencer_id}")
async def get_influencer_public_profile(influencer_id: str, current_user=Depends(get_current_user)):
    """Fetches a creator's public discovery profile by profile ID or user ID."""
    from bson import ObjectId

    db = get_database()
    q_or = [{"user_id": influencer_id}, {"username": influencer_id}]
    if ObjectId.is_valid(influencer_id):
        q_or.insert(0, {"_id": ObjectId(influencer_id)})
    doc = await db["influencer_profiles"].find_one({"$or": q_or})
    if not doc:
        raise HTTPException(status_code=404, detail="Influencer profile not found")

    doc["id"] = str(doc.pop("_id"))
    return {"success": True, "data": doc}