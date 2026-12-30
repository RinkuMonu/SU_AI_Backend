from fastapi import APIRouter, Depends, HTTPException
from app.core.security import get_current_user, CurrentUser
from app.core.database import get_database
from bson import ObjectId
from datetime import datetime, timezone
from pydantic import BaseModel
from typing import Optional
import logging
import re

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/influencer/marketplace", tags=["Influencer Marketplace"])

async def _uid_candidates(db, user_id: str) -> list[str]:
    prof = await db["influencer_profiles"].find_one({"user_id": user_id}, {"_id": 1})
    return [user_id] + ([str(prof["_id"])] if prof else [])

@router.get("/campaigns")
async def get_marketplace_campaigns(current_user: CurrentUser = Depends(get_current_user)):
    db = get_database()
    uid_cands = await _uid_candidates(db, str(current_user.id))
    
    # Show only campaigns targeted at this influencer OR explicitly open/public marketplace listings
    cursor = db["influencer_campaigns"].find({
        "$or": [
            {"influencer_id": {"$in": uid_cands}},
            {"influencer_id": None, "status": "pending"},
            {"is_public": True, "status": "pending"},
        ]
    }).sort("created_at", -1)
    campaigns = await cursor.to_list(length=100)
    
    results = []
    for c in campaigns:
        c["id"] = str(c.pop("_id"))
        
        # Attach business info safely
        biz_id = str(c.get("business_id") or "")
        business = await db["businesses"].find_one({"_id": ObjectId(biz_id)}) if ObjectId.is_valid(biz_id) else None
        if business:
            c["business_name"] = business.get("name") or business.get("business_name") or "Unknown Business"
            c["business_category"] = business.get("category", "")
            c["business_logo"] = business.get("logo") or business.get("logo_url") or ""
        else:
            c["business_name"] = "Unknown Business"

        if not c.get("conversation_id"):
            conv = await db["conversations"].find_one(
                {"campaign_id": c["id"], "creator_user_id": str(current_user.id)},
                {"_id": 1},
            )
            if conv:
                c["conversation_id"] = str(conv["_id"])
        
        results.append(c)
        
    return {"success": True, "data": results}

class ApplicationPayload(BaseModel):
    message: str
    proposed_price: Optional[float] = None
    action: Optional[str] = "apply"

@router.post("/campaigns/{campaign_id}/apply")
async def apply_for_campaign(
    campaign_id: str,
    payload: ApplicationPayload,
    current_user: CurrentUser = Depends(get_current_user)
):
    if str(current_user.role or "").lower() not in {"influencer", "creator"}:
        raise HTTPException(status_code=403, detail="Only influencers can apply to campaigns")
    db = get_database()
    uid_cands = await _uid_candidates(db, str(current_user.id))
    now = datetime.now(timezone.utc)
    
    if ObjectId.is_valid(campaign_id):
        campaign = await db["influencer_campaigns"].find_one({"_id": ObjectId(campaign_id)})
    else:
        campaign = await db["influencer_campaigns"].find_one({"$or": [{"_id": campaign_id}, {"id": campaign_id}]})
        
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")

    target_inf = campaign.get("influencer_id")
    is_private_invite = bool(target_inf and str(target_inf) in uid_cands)
    if target_inf and not is_private_invite and not campaign.get("is_public"):
        raise HTTPException(status_code=403, detail="You are not invited to this private campaign")

    req_action = str(payload.action or "apply").strip().lower()
    raw_msg = (payload.message or "").strip()
    if req_action == "negotiate" or raw_msg.startswith("[Negotiation Proposal]"):
        eff_action = "negotiate"
    elif req_action == "accept" or is_private_invite:
        eff_action = "accept"
    else:
        eff_action = "apply"

    existing = await db["campaign_applications"].find_one({
        "campaign_id": campaign_id,
        "influencer_id": str(current_user.id)
    })

    if existing:
        existing_status = str(existing.get("status") or "").lower()
        if existing_status == "accepted" and eff_action == "accept":
            existing_collab = await db["collaborations"].find_one(
                {"campaign_id": campaign_id, "influencer_id": str(current_user.id)}
            )
            return {
                "success": True,
                "message": "Collaboration invitation already accepted.",
                "data": {
                    "status": "accepted",
                    "collaboration_id": str(existing_collab["_id"]) if existing_collab else None,
                    "conversation_id": campaign.get("conversation_id") or (existing_collab.get("conversation_id") if existing_collab else None),
                },
            }
        if eff_action == "apply" and existing_status not in {"pending", "rejected"}:
            raise HTTPException(status_code=400, detail="Already applied to this campaign")

    target_app_status = "accepted" if eff_action == "accept" else ("negotiation" if eff_action == "negotiate" else "pending")
    target_camp_status = "accepted" if eff_action == "accept" else ("negotiation" if eff_action == "negotiate" else "applied")
    final_price = payload.proposed_price if payload.proposed_price is not None else campaign.get("budget")

    if existing:
        await db["campaign_applications"].update_one(
            {"_id": existing["_id"]},
            {
                "$set": {
                    "message": raw_msg or existing.get("message") or "",
                    "proposed_price": final_price,
                    "status": target_app_status,
                    "updated_at": now,
                }
            },
        )
    else:
        app_doc = {
            "campaign_id": campaign_id,
            "influencer_id": str(current_user.id),
            "business_id": str(campaign.get("business_id") or ""),
            "message": raw_msg,
            "proposed_price": final_price,
            "status": target_app_status,
            "created_at": now,
            "updated_at": now,
        }
        await db["campaign_applications"].insert_one(app_doc)

    # Resolve business owner & creator identity for collaboration, chat & notification
    biz_id = str(campaign.get("business_id") or "")
    business = await db["businesses"].find_one({"_id": ObjectId(biz_id)}) if ObjectId.is_valid(biz_id) else None
    biz_owner_id = ""
    biz_name = "Partner Business"
    if business:
        biz_owner_id = str(
            business.get("owner_id")
            or business.get("ownerId")
            or business.get("user_id")
            or business.get("userId")
            or ""
        )
        biz_name = business.get("name") or business.get("business_name") or biz_name

    inf_prof = await db["influencer_profiles"].find_one({"user_id": str(current_user.id)})
    inf_name = (
        (inf_prof.get("full_name") or inf_prof.get("fullName") or inf_prof.get("username"))
        if inf_prof
        else None
    ) or getattr(current_user, "name", None) or "Creator"

    raw_brief = str(campaign.get("ai_pitch_message") or campaign.get("name") or campaign.get("title") or "")
    m = re.match(r"^\[Campaign:\s*([^\]]+)\]", raw_brief)
    camp_title = campaign.get("name") or campaign.get("title") or (m.group(1).strip() if m else "Brand Collaboration")

    collab_id: Optional[str] = None
    conv_id: Optional[str] = None

    if eff_action == "accept":
        try:
            agreed_amt = float(final_price or 0.0)
        except (TypeError, ValueError):
            agreed_amt = 0.0

        await db["collaborations"].update_one(
            {"campaign_id": campaign_id, "influencer_id": str(current_user.id)},
            {
                "$set": {
                    "campaign_id": campaign_id,
                    "business_id": biz_id,
                    "hirer_id": biz_owner_id,
                    "influencer_id": str(current_user.id),
                    "application_id": str(existing["_id"]) if existing else campaign_id,
                    "title": camp_title,
                    "campaign_name": camp_title,
                    "brand_name": biz_name,
                    "agreed_price": agreed_amt,
                    "payout_amount": agreed_amt,
                    "deliverables": campaign.get("deliverables") or [],
                    "status": "active",
                    "canonical_status": "ACCEPTED",
                    "updated_at": now,
                },
                "$setOnInsert": {
                    "start_date": now,
                    "created_at": now,
                },
            },
            upsert=True,
        )
        collab_doc = await db["collaborations"].find_one(
            {"campaign_id": campaign_id, "influencer_id": str(current_user.id)}
        )
        collab_id = str(collab_doc["_id"]) if collab_doc else None

        if biz_owner_id and biz_owner_id != str(current_user.id):
            try:
                from app.services.chat_service import ChatService
                conv = await ChatService.get_or_create_conversation(
                    current_user_id=str(current_user.id),
                    business_user_id=biz_owner_id,
                    creator_user_id=str(current_user.id),
                    collaboration_id=collab_id or campaign_id,
                    campaign_id=campaign_id,
                    initial_message=None,
                )
                conv_id = str(conv["_id"])
                budget_txt = f" (₹{agreed_amt:,.0f})" if agreed_amt > 0 else ""
                chat_txt = (
                    f"Accepted '{camp_title}'{budget_txt}: {raw_msg}"
                    if raw_msg
                    else f"I have accepted your collaboration invite for '{camp_title}'{budget_txt} and am ready to proceed."
                )
                await ChatService.send_message(
                    conversation_id=conv_id,
                    sender_id=str(current_user.id),
                    text=chat_txt,
                    message_type="text",
                )
                if collab_doc:
                    await db["collaborations"].update_one(
                        {"_id": collab_doc["_id"]},
                        {"$set": {"conversation_id": conv_id}},
                    )
            except Exception as chat_err:
                logger.warning("Could not create/send acceptance chat for campaign %s: %s", campaign_id, chat_err)

        if biz_owner_id:
            try:
                from app.services.influencer_dashboard_service import InfluencerDashboardService
                await InfluencerDashboardService.create_notification_idempotent(
                    user_id=biz_owner_id,
                    notif_type="collaboration_accepted",
                    title=f"{inf_name} Accepted: {camp_title}",
                    message=f"{inf_name} accepted your collaboration request for '{camp_title}'. Check Messages & Collaborations.",
                    dedupe_key=f"camp_accept:{campaign_id}:{current_user.id}",
                    action_url="/influencers?tab=collaborations",
                    meta={"campaign_id": campaign_id, "collaboration_id": collab_id, "conversation_id": conv_id},
                    db=db,
                )
            except Exception as notif_err:
                logger.warning("Could not emit business notification for campaign %s: %s", campaign_id, notif_err)

    elif eff_action == "negotiate" and biz_owner_id:
        try:
            from app.services.influencer_dashboard_service import InfluencerDashboardService
            await InfluencerDashboardService.create_notification_idempotent(
                user_id=biz_owner_id,
                notif_type="collaboration_negotiation",
                title=f"Negotiation Update: {camp_title}",
                message=f"{inf_name} proposed changes on '{camp_title}': {raw_msg[:180]}",
                dedupe_key=f"camp_neg:{campaign_id}:{current_user.id}:{int(now.timestamp()) // 5}",
                action_url="/influencers?tab=collaborations",
                meta={"campaign_id": campaign_id},
                db=db,
            )
        except Exception as notif_err:
            logger.warning("Could not emit negotiation notification for campaign %s: %s", campaign_id, notif_err)

    if is_private_invite or eff_action in {"accept", "negotiate"}:
        camp_set: dict = {"status": target_camp_status, "updated_at": now}
        if conv_id:
            camp_set["conversation_id"] = conv_id
        if collab_id:
            camp_set["collaboration_id"] = collab_id
        await db["influencer_campaigns"].update_one({"_id": campaign["_id"]}, {"$set": camp_set})

    return {
        "success": True,
        "message": (
            "Collaboration request accepted and brand notified."
            if eff_action == "accept"
            else "Response submitted successfully."
        ),
        "data": {
            "status": target_app_status,
            "collaboration_id": collab_id,
            "conversation_id": conv_id,
        },
    }

@router.post("/campaigns/{campaign_id}/decline")
async def decline_campaign_invite(
    campaign_id: str,
    current_user: CurrentUser = Depends(get_current_user)
):
    if str(current_user.role or "").lower() not in {"influencer", "creator"}:
        raise HTTPException(status_code=403, detail="Only influencers can decline campaign invites")
    db = get_database()
    uid_cands = await _uid_candidates(db, str(current_user.id))
    now = datetime.now(timezone.utc)

    campaign = (
        await db["influencer_campaigns"].find_one({"_id": ObjectId(campaign_id)})
        if ObjectId.is_valid(campaign_id)
        else await db["influencer_campaigns"].find_one({"$or": [{"_id": campaign_id}, {"id": campaign_id}]})
    )
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")

    target_inf = campaign.get("influencer_id")
    if target_inf and str(target_inf) not in uid_cands:
        raise HTTPException(status_code=403, detail="Not authorized to decline this campaign")

    await db["influencer_campaigns"].update_one(
        {"_id": campaign["_id"]},
        {"$set": {"status": "declined", "declined_by": str(current_user.id), "updated_at": now}},
    )
    await db["campaign_applications"].update_many(
        {"campaign_id": campaign_id, "influencer_id": {"$in": uid_cands}},
        {"$set": {"status": "rejected", "updated_at": now}},
    )
    return {"success": True, "message": "Campaign invitation declined"}

@router.get("/applications")
async def get_my_applications(current_user: CurrentUser = Depends(get_current_user)):
    db = get_database()
    
    cursor = db["campaign_applications"].find({"influencer_id": str(current_user.id)}).sort("created_at", -1)
    apps = await cursor.to_list(length=100)
    
    results = []
    for app in apps:
        app["id"] = str(app.pop("_id"))
        
        # Attach campaign info safely
        camp_id = str(app.get("campaign_id") or "")
        camp = await db["influencer_campaigns"].find_one({"_id": ObjectId(camp_id)}) if ObjectId.is_valid(camp_id) else None
        if not camp and ObjectId.is_valid(camp_id):
            camp = await db["campaigns"].find_one({"_id": ObjectId(camp_id)})
        if camp:
            app["campaign_name"] = camp.get("name") or camp.get("title") or "Campaign Invitation"
            app["budget"] = camp.get("budget", 0)
            
            # Attach business info safely
            biz_id = str(camp.get("business_id") or "")
            business = await db["businesses"].find_one({"_id": ObjectId(biz_id)}) if ObjectId.is_valid(biz_id) else None
            if business:
                app["business_name"] = business.get("name") or business.get("business_name") or "Unknown Business"
            
        results.append(app)
        
    return {"success": True, "data": results}
