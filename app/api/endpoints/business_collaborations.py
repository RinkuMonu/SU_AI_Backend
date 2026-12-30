from fastapi import APIRouter, Depends, HTTPException, status
from app.core.security import get_current_user, CurrentUser
from app.core.database import get_database
from bson import ObjectId
from datetime import datetime, timezone
from app.models.collaboration import Collaboration

router = APIRouter(prefix="/business/collaborations", tags=["Business Collaborations"])

@router.get("/applications")
async def get_incoming_applications(current_user: CurrentUser = Depends(get_current_user)):
    # Check if business user
    db = get_database()
    uid = str(current_user.id)
    business = await db["businesses"].find_one({"$or": [{"owner_id": uid}, {"ownerId": uid}, {"user_id": uid}, {"userId": uid}]})
    if not business:
        return {"success": True, "data": []}
        
    business_id = str(business["_id"])
    
    apps_cursor = db["campaign_applications"].find({"business_id": business_id, "status": "pending"}).sort("created_at", -1)
    apps = await apps_cursor.to_list(length=100)
    
    result = []
    for app in apps:
        app["id"] = str(app["_id"])
        app.pop("_id", None)
        
        # Attach influencer profile info
        inf_id = str(app.get("influencer_id") or "")
        inf_q = [{"user_id": inf_id}]
        if ObjectId.is_valid(inf_id):
            inf_q.append({"_id": ObjectId(inf_id)})
        inf_profile = await db["influencer_profiles"].find_one({"$or": inf_q})
        if inf_profile:
            app["influencer_name"] = inf_profile.get("name") or inf_profile.get("username") or "Unknown Influencer"
            app["influencer_category"] = inf_profile.get("category", "")
        else:
            app["influencer_name"] = "Unknown Influencer"
            app["influencer_category"] = ""
            
        # Attach campaign info safely (check influencer_campaigns then campaigns)
        camp_id = str(app.get("campaign_id") or "")
        camp = None
        if ObjectId.is_valid(camp_id):
            camp = await db["influencer_campaigns"].find_one({"_id": ObjectId(camp_id)})
            if not camp:
                camp = await db["campaigns"].find_one({"_id": ObjectId(camp_id)})
        if camp:
            app["campaign_name"] = camp.get("name") or camp.get("title") or "Unnamed Campaign"
        else:
            app["campaign_name"] = "Unknown Campaign"
            
        result.append(app)
        
    return {"success": True, "data": result}

@router.put("/applications/{app_id}/status")
async def update_application_status(
    app_id: str,
    payload: dict,
    current_user: CurrentUser = Depends(get_current_user)
):
    db = get_database()
    uid = str(current_user.id)
    business = await db["businesses"].find_one({"$or": [{"owner_id": uid}, {"ownerId": uid}, {"user_id": uid}, {"userId": uid}]})
    if not business:
        return {"success": True, "data": []}
        
    if not ObjectId.is_valid(app_id):
        raise HTTPException(status_code=400, detail="Invalid ID")
        
    application = await db["campaign_applications"].find_one({"_id": ObjectId(app_id)})
    if not application:
        raise HTTPException(status_code=404, detail="Application not found")
        
    if application["business_id"] != str(business["_id"]):
        raise HTTPException(status_code=403, detail="Not authorized")
        
    new_status = payload.get("status")
    if new_status not in ["accepted", "rejected"]:
        raise HTTPException(status_code=400, detail="Invalid status")
        
    await db["campaign_applications"].update_one(
        {"_id": ObjectId(app_id)},
        {"$set": {"status": new_status, "updated_at": datetime.now(timezone.utc)}}
    )
    
    # If accepted, automatically create a collaboration
    if new_status == "accepted":
        collab = Collaboration(
            campaign_id=application["campaign_id"],             
            business_id=application["business_id"],
            influencer_id=application["influencer_id"],
            application_id=app_id,
            agreed_price=application.get("proposed_price") or 0.0,
            status="active"
        )
        collab_res = await db["collaborations"].insert_one(collab.model_dump(by_alias=True, exclude={"id"}))
        collab_id = str(collab_res.inserted_id)

        # Link or activate persistent conversation
        try:
            from app.services.chat_service import ChatService
            await ChatService.get_or_create_conversation(
                current_user_id=str(current_user.id),
                business_user_id=str(business.get("owner_id") or current_user.id),
                creator_user_id=str(application["influencer_id"]),
                collaboration_id=collab_id,
                campaign_id=str(application["campaign_id"]),
                initial_message="Collaboration confirmed! Let's discuss details and next steps here."
            )
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning(f"Could not auto-create conversation for collaboration: {e}")
        
    return {"success": True, "message": f"Application {new_status}"}

@router.get("")
async def get_active_collaborations(current_user: CurrentUser = Depends(get_current_user)):
    db = get_database()
    uid = str(current_user.id)
    business = await db["businesses"].find_one({
        "$or": [{"owner_id": uid}, {"ownerId": uid}, {"user_id": uid}, {"userId": uid}]
    })
    if not business:
        return {"success": True, "data": []}

    business_id = str(business["_id"])
    collabs_cursor = db["collaborations"].find({"business_id": business_id}).sort("created_at", -1)
    collabs = await collabs_cursor.to_list(length=100)

    seen_hr_ids = set()
    result = []
    for c in collabs:
        c["id"] = str(c["_id"])
        c.pop("_id", None)
        if c.get("hiring_request_id"):
            seen_hr_ids.add(str(c["hiring_request_id"]))

        # Attach influencer profile info (public fields only)
        inf_profile = await db["influencer_profiles"].find_one({"user_id": c["influencer_id"]})
        if inf_profile:
            c["influencer_name"] = inf_profile.get("full_name") or inf_profile.get("username") or "Creator"
            c["influencer_username"] = (inf_profile.get("username") or "").lstrip("@")
            c["influencer_image"] = inf_profile.get("profile_image") or ""

        # Attach campaign info safely
        camp_id = str(c.get("campaign_id") or "")
        if camp_id and ObjectId.is_valid(camp_id):
            camp = await db["campaigns"].find_one({"_id": ObjectId(camp_id)})
            if camp:
                c["campaign_name"] = camp.get("name", camp.get("title", c.get("campaign_name", "Collaboration")))
        c.setdefault("campaign_name", c.get("title") or "Collaboration")
        result.append(c)

    # Also include shared hiring_requests not yet represented in collaborations
    from app.services.marketplace_service import MarketplaceService
    hr_docs = await db["hiring_requests"].find({
        "$or": [{"business_id": business_id}, {"hirer_id": uid}]
    }).sort("created_at", -1).to_list(length=100)
    for hr in hr_docs:
        hr_id = str(hr["_id"])
        if hr_id in seen_hr_ids:
            continue
        formatted = await MarketplaceService.format_collaboration_request(
            hr, viewer_user_id=uid, viewer_role="business", db=db
        )
        result.append(formatted)

    return {"success": True, "data": result}

@router.get("/{collaboration_id}/submissions")
async def get_collaboration_submissions(
    collaboration_id: str,
    current_user: CurrentUser = Depends(get_current_user)
):
    from app.services.collaboration_workspace_service import CollaborationWorkspaceService
    role = str(getattr(current_user, "role", "") or "").lower()
    subs = await CollaborationWorkspaceService.list_submissions(
        collab_or_hr_id=collaboration_id,
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, "data": subs}


@router.get("/{collaboration_id}")
async def get_business_collaboration_detail(
    collaboration_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    from app.services.collaboration_workspace_service import CollaborationWorkspaceService
    role = str(getattr(current_user, "role", "") or "").lower()
    ws = await CollaborationWorkspaceService.get_workspace(
        collab_or_hr_id=collaboration_id,
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, "data": ws}


@router.put("/submissions/{submission_id}/review")
async def review_submission(
    submission_id: str,
    payload: dict,
    current_user: CurrentUser = Depends(get_current_user)
):
    db = get_database()
    uid = str(current_user.id)
    business = await db["businesses"].find_one({
        "$or": [{"owner_id": uid}, {"ownerId": uid}, {"user_id": uid}, {"userId": uid}]
    })
    if not business:
        raise HTTPException(status_code=403, detail="Only business owners can review submissions")

    if not ObjectId.is_valid(submission_id):
        raise HTTPException(status_code=400, detail="Invalid submission ID")
    sub = await db["content_submissions"].find_one({"_id": ObjectId(submission_id)})
    if not sub or str(sub.get("business_id")) != str(business["_id"]):
        raise HTTPException(status_code=404, detail="Submission not found")

    collab_ref = str(sub.get("collaboration_id") or sub.get("hiring_request_id") or "")
    if not collab_ref:
        raise HTTPException(status_code=404, detail="Associated collaboration not found")

    raw_action = payload.get("action") or payload.get("status") or ""
    feedback = payload.get("feedback") or payload.get("review_notes") or ""
    from app.services.collaboration_workspace_service import CollaborationWorkspaceService

    res = await CollaborationWorkspaceService.review_submission(
        collab_or_hr_id=collab_ref,
        submission_id=submission_id,
        user_id=uid,
        user_role="business",
        payload={"action": raw_action, "feedback": feedback, "deliverable_id": sub.get("deliverable_id")},
        db=db,
    )

    # Preserve pending InfluencerEarning generation when approved
    if res.get("submission", {}).get("status") == "APPROVED":
        collab = None
        if ObjectId.is_valid(collab_ref):
            collab = await db["collaborations"].find_one({"_id": ObjectId(collab_ref)})
        try:
            agreed_price = float((collab or {}).get("agreed_price") or 0)
        except (TypeError, ValueError):
            agreed_price = 0.0
        if collab and agreed_price > 0:
            existing_earning = await db["influencer_earnings"].find_one({"collaboration_id": str(collab["_id"])})
            if not existing_earning:
                camp_name = collab.get("campaign_name") or collab.get("title") or "Campaign"
                if collab.get("campaign_id") and ObjectId.is_valid(str(collab["campaign_id"])):
                    camp = await db["influencer_campaigns"].find_one({"_id": ObjectId(str(collab["campaign_id"]))})
                    if camp:
                        camp_name = camp.get("name", camp_name)
                earning_doc = {
                    "influencer_id": collab.get("influencer_id") or collab.get("influencerId") or sub.get("influencer_id") or "",
                    "campaign_id": collab.get("campaign_id", ""),
                    "collaboration_id": str(collab["_id"]),
                    "business_name": business.get("business_name") or business.get("name") or "Brand Partner",
                    "campaign_name": camp_name,
                    "amount": agreed_price,
                    "status": "pending",
                    "created_at": datetime.now(timezone.utc),
                    "updated_at": datetime.now(timezone.utc),
                }
                await db["influencer_earnings"].insert_one(earning_doc)

    return {"success": True, "message": f"Content {res['submission']['status']}", "data": res}