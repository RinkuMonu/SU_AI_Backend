from fastapi import APIRouter, Depends, HTTPException, status
from app.core.security import get_current_user, CurrentUser
from app.core.database import get_database
from bson import ObjectId
from datetime import datetime, timezone
from app.models.content_submission import ContentSubmission

router = APIRouter(prefix="/influencer/content", tags=["Influencer Content"])

@router.get("")
async def get_my_submissions(current_user: CurrentUser = Depends(get_current_user)):
    if str(current_user.role or "").lower() not in {"influencer", "creator"}:
        raise HTTPException(status_code=403, detail="Only influencers can access content submissions")
        
    db = get_database()
    uid = str(current_user.id)
    prof = await db["influencer_profiles"].find_one({"user_id": uid})
    uid_cands = [uid] + ([str(prof["_id"])] if prof else [])
    cursor = db["content_submissions"].find({"influencer_id": {"$in": uid_cands}}).sort("submitted_at", -1)
    subs = await cursor.to_list(length=100)
    
    result = []
    for s in subs:
        s["id"] = str(s["_id"])
        s.pop("_id", None)
        result.append(s)
        
    return {"success": True, "data": result}

@router.get("/collaborations")
async def get_my_collaborations(current_user: CurrentUser = Depends(get_current_user)):
    if str(current_user.role or "").lower() not in {"influencer", "creator"}:
        raise HTTPException(status_code=403, detail="Only influencers can access collaborations")
    db = get_database()
    uid = str(current_user.id)
    prof = await db["influencer_profiles"].find_one({"user_id": uid})
    uid_cands = [uid] + ([str(prof["_id"])] if prof else [])
    
    cursor = db["collaborations"].find({"influencer_id": {"$in": uid_cands}}).sort("created_at", -1)
    collabs = await cursor.to_list(length=100)
    
    result = []
    for c in collabs:
        c["id"] = str(c.pop("_id"))
        
        # Attach campaign info safely
        camp_id = str(c.get("campaign_id") or "")
        camp = await db["influencer_campaigns"].find_one({"_id": ObjectId(camp_id)}) if ObjectId.is_valid(camp_id) else None
        if camp:
            c["campaign_name"] = camp.get("name", "Campaign")
            biz_id = str(camp.get("business_id") or "")
            business = await db["businesses"].find_one({"_id": ObjectId(biz_id)}) if ObjectId.is_valid(biz_id) else None
            if business:
                c["business_name"] = business.get("name") or business.get("business_name") or "Unknown Brand"
                
        result.append(c)
        
    return {"success": True, "data": result}

@router.post("/{collaboration_id}")
async def submit_content(
    collaboration_id: str,
    payload: dict,
    current_user: CurrentUser = Depends(get_current_user)
):
    if current_user.role not in {"influencer", "creator"}:
        raise HTTPException(status_code=403, detail="Only influencers can submit campaign content")

    from app.services.collaboration_workspace_service import CollaborationWorkspaceService
    sub = await CollaborationWorkspaceService.submit_content(
        collab_or_hr_id=collaboration_id,
        user_id=str(current_user.id),
        user_role=str(current_user.role),
        payload=payload,
    )
    return {"success": True, "message": "Content submitted for review", "data": sub}

@router.put("/{submission_id}/live-url")
async def update_live_url(
    submission_id: str,
    payload: dict,
    current_user: CurrentUser = Depends(get_current_user)
):
    if current_user.role not in {"influencer", "creator"}:
        raise HTTPException(status_code=403, detail="Only influencers can update live URLs")

    db = get_database()
    if not ObjectId.is_valid(submission_id):
        raise HTTPException(status_code=400, detail="Invalid submission ID")
    sub = await db["content_submissions"].find_one({"_id": ObjectId(submission_id)})

    if not sub or str(sub.get("influencer_id")) != str(current_user.id):
        raise HTTPException(status_code=404, detail="Submission not found")

    from app.services.collaboration_workspace_service import validate_safe_file_url
    live_url = validate_safe_file_url(str(payload.get("live_url") or ""), "live_url")
    now = datetime.now(timezone.utc)
    await db["content_submissions"].update_one(
        {"_id": ObjectId(submission_id)},
        {
            "$set": {
                "live_url": live_url,
                "status": "PUBLISHED",
                "published_at": now,
                "updated_at": now,
            }
        }
    )

    if sub.get("collaboration_id") and ObjectId.is_valid(str(sub["collaboration_id"])):
        await db["collaborations"].update_one(
            {"_id": ObjectId(str(sub["collaboration_id"]))},
            {"$set": {"status": "completed", "canonical_status": "COMPLETED", "updated_at": now}}
        )
    if sub.get("hiring_request_id") and ObjectId.is_valid(str(sub["hiring_request_id"])):
        await db["hiring_requests"].update_one(
            {"_id": ObjectId(str(sub["hiring_request_id"]))},
            {"$set": {"status": "COMPLETED", "completed_at": now, "updated_at": now}}
        )

    return {"success": True, "message": "Live URL saved and collaboration marked as completed"}

