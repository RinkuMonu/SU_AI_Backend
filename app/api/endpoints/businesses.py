from fastapi import APIRouter, Depends, status, HTTPException
from app.core.security import get_current_user, CurrentUser
from app.core.database import get_database
from app.schemas.business import BusinessCreate, BusinessUpdate, BusinessResponse
from app.models.business import Business
from bson import ObjectId
from datetime import datetime, timezone

router = APIRouter()

@router.post("/")
async def create_business(req: BusinessCreate, current_user: CurrentUser = Depends(get_current_user)):
    db = get_database()
    uid = str(current_user["id"])
    now = datetime.now(timezone.utc)
    
    # Auto-upgrade user account type and role to business/businessman
    if ObjectId.is_valid(uid):
        await db["users"].update_one(
            {"_id": ObjectId(uid)},
            {"$set": {"accountType": "business", "role": "businessman", "updated_at": now}}
        )
        await db["pending_users"].update_one(
            {"_id": ObjectId(uid)},
            {"$set": {"accountType": "business", "role": "businessman", "updated_at": now}}
        )

    # Check existing business by ownerId or owner_id
    existing = await db["businesses"].find_one({
        "$or": [
            {"ownerId": uid},
            {"owner_id": uid},
            {"ownerId": ObjectId(uid) if ObjectId.is_valid(uid) else uid},
            {"owner_id": ObjectId(uid) if ObjectId.is_valid(uid) else uid}
        ]
    })
    
    update_data = req.model_dump(exclude_none=True)
    update_data["updated_at"] = now
    
    if existing:
        await db["businesses"].update_one(
            {"_id": existing["_id"]},
            {"$set": update_data}
        )
        updated = await db["businesses"].find_one({"_id": existing["_id"]})
        updated["id"] = str(updated.pop("_id"))
        return {
            "success": True,
            "message": "Business profile updated successfully",
            "data": updated
        }

    business = Business(
        ownerId=uid,
        **req.model_dump()
    )
    doc = business.model_dump(by_alias=True, exclude={"id"})
    doc["owner_id"] = uid
    doc["created_at"] = now
    doc["updated_at"] = now
    res = await db["businesses"].insert_one(doc)
    doc["id"] = str(res.inserted_id)
    doc.pop("_id", None)
    return {
        "success": True,
        "message": "Business created successfully",
        "data": doc
    }


@router.get("/")
async def get_businesses(current_user: CurrentUser = Depends(get_current_user)):
    uid = str(current_user["id"])
    db = get_database()
    docs = await db["businesses"].find({
        "$or": [
            {"owner_id": uid},
            {"ownerId": uid},
            {"user_id": uid},
            {"userId": uid}
        ]
    }).to_list(length=100)
    for d in docs:
        d["id"] = str(d.pop("_id"))
    return {
        "success": True,
        "data": docs
    }

@router.get("/me")
async def get_my_business(current_user: CurrentUser = Depends(get_current_user)):
    db = get_database()
    owner_str = str(current_user["id"])
    owner_oid = ObjectId(owner_str) if ObjectId.is_valid(owner_str) else owner_str
    
    # 1. Fetch user document to read social credentials or basic user details
    user_doc = await db["users"].find_one({"_id": owner_oid}) if ObjectId.is_valid(owner_str) else None
    
    query = {
        "$or": [
            {"ownerId": owner_str},
            {"ownerId": owner_oid},
            {"owner_id": owner_str},
            {"owner_id": owner_oid},
            {"user_id": owner_str},
            {"user_id": owner_oid},
            {"userId": owner_str},
            {"userId": owner_oid},
        ]
    }
    doc = await db["businesses"].find_one(query)
    
    # Check linkedin_connections for active LinkedIn
    conn = await db["linkedin_connections"].find_one({"user_id": owner_str})
    if not conn and user_doc and user_doc.get("email"):
        conn = await db["linkedin_connections"].find_one({"email": user_doc["email"]})

    if not doc:
        # Never auto-create a Business record until the user has actually chosen a business role
        # (prevents brand-new role=None or influencer accounts from skipping /select-role).
        user_role = str((user_doc.get("role") if user_doc else "") or "").strip().lower()
        if user_role not in {"businessman", "business", "merchant", "brand", "entrepreneur", "corporate"}:
            return {
                "success": False,
                "data": None,
                "detail": "Business profile has not been initialized yet.",
            }
        now = datetime.now(timezone.utc)
        user_name = (user_doc.get("fullName") or user_doc.get("name") or "My") if user_doc else "My"
        new_biz = {
            "ownerId": owner_str,
            "owner_id": owner_str,
            "userId": owner_str,
            "user_id": owner_str,
            "businessName": f"{user_name}'s Business" if user_name != "My" else "My Business",
            "business_name": f"{user_name}'s Business" if user_name != "My" else "My Business",
            "businessType": "Retail",
            "industry": "General",
            "created_at": now,
            "updated_at": now,
        }
        # Populate social tokens if available on user or connections
        if user_doc:
            if user_doc.get("linkedin_author_id"):
                new_biz["linkedin_author_id"] = user_doc["linkedin_author_id"]
            if user_doc.get("linkedin_access_token"):
                new_biz["linkedin_access_token"] = user_doc["linkedin_access_token"]
            if user_doc.get("linkedin_connected") is not None:
                new_biz["linkedin_connected"] = user_doc["linkedin_connected"]
            if user_doc.get("instagram_access_token"):
                new_biz["instagram_access_token"] = user_doc["instagram_access_token"]
            if user_doc.get("fb_page_access_token"):
                new_biz["fb_page_access_token"] = user_doc["fb_page_access_token"]
                new_biz["fb_access_token"] = user_doc["fb_page_access_token"]
            if user_doc.get("fb_page_id"):
                new_biz["fb_page_id"] = user_doc["fb_page_id"]

        if conn and conn.get("connected"):
            if not new_biz.get("linkedin_author_id") and conn.get("author_id"):
                new_biz["linkedin_author_id"] = conn["author_id"]
            if not new_biz.get("linkedin_access_token") and conn.get("access_token"):
                new_biz["linkedin_access_token"] = conn["access_token"]
            new_biz["linkedin_connected"] = True

        res = await db["businesses"].insert_one(new_biz)
        doc = await db["businesses"].find_one({"_id": res.inserted_id})
    else:
        # If business doc exists but missing LinkedIn tokens, sync from user_doc or conn
        sync_updates = {}
        if not doc.get("linkedin_author_id"):
            li_author = (user_doc and user_doc.get("linkedin_author_id")) or (conn and conn.get("author_id"))
            if li_author:
                sync_updates["linkedin_author_id"] = li_author
        if not doc.get("linkedin_access_token"):
            li_token = (user_doc and user_doc.get("linkedin_access_token")) or (conn and conn.get("access_token"))
            if li_token:
                sync_updates["linkedin_access_token"] = li_token
        if not doc.get("linkedin_connected"):
            if (user_doc and user_doc.get("linkedin_connected")) or (conn and conn.get("connected")):
                sync_updates["linkedin_connected"] = True
            elif sync_updates.get("linkedin_author_id") and sync_updates.get("linkedin_access_token"):
                sync_updates["linkedin_connected"] = True

        if sync_updates:
            await db["businesses"].update_one({"_id": doc["_id"]}, {"$set": sync_updates})
            doc.update(sync_updates)

    doc["id"] = str(doc.pop("_id"))
    return {
        "success": True,
        "data": doc,
        **doc
    }

@router.put("/me")
async def update_my_business(req: dict, current_user: CurrentUser = Depends(get_current_user)):
    now = datetime.now(timezone.utc)
    db = get_database()
    owner_str = str(current_user["id"])
    owner_oid = ObjectId(owner_str) if ObjectId.is_valid(owner_str) else owner_str
    query = {
        "$or": [
            {"ownerId": owner_str},
            {"ownerId": owner_oid},
            {"owner_id": owner_str},
            {"owner_id": owner_oid},
            {"user_id": owner_str},
            {"user_id": owner_oid},
            {"userId": owner_str},
            {"userId": owner_oid},
        ]
    }
    clean_req = {k: v for k, v in req.items() if v is not None}
    clean_req["updated_at"] = now
    
    insert_defaults = {
        "ownerId": owner_str,
        "owner_id": owner_str,
        "userId": owner_str,
        "user_id": owner_str,
        "businessName": clean_req.get("businessName") or clean_req.get("business_name") or "My Business",
        "business_name": clean_req.get("business_name") or clean_req.get("businessName") or "My Business",
        "businessType": "Retail",
        "industry": "General",
        "created_at": now,
    }
    only_insert = {k: v for k, v in insert_defaults.items() if k not in clean_req}
    biz_op = {"$set": clean_req}
    if only_insert:
        biz_op["$setOnInsert"] = only_insert

    # Always allow upsert so that settings saved from social integration pages are NEVER lost
    await db["businesses"].update_one(query, biz_op, upsert=True)

    # Sync business name to users collection so profile always reflects business identity
    biz_title = clean_req.get("businessName") or clean_req.get("business_name") or clean_req.get("name")
    if biz_title and str(biz_title).strip() and not str(biz_title).strip().startswith("User "):
        clean_biz_title = str(biz_title).strip()
        if ObjectId.is_valid(owner_str):
            await db["users"].update_one(
                {"_id": owner_oid},
                {"$set": {
                    "name": clean_biz_title,
                    "fullName": clean_biz_title,
                    "businessName": clean_biz_title,
                    "business_name": clean_biz_title,
                    "updated_at": now
                }}
            )
    
    # Sync Facebook credentials if non-empty values are provided (never wipe or store plaintext in encrypted fields)
    fb_pid = (clean_req.get("fb_page_id") or "").strip() if isinstance(clean_req.get("fb_page_id"), str) else clean_req.get("fb_page_id")
    fb_tok = (clean_req.get("fb_access_token") or clean_req.get("fb_page_access_token") or "").strip()
    if fb_pid or fb_tok:
        from app.services.instagram_service import encrypt_token
        fb_user_update = {"updated_at": now}
        if fb_pid:
            fb_user_update["fb_page_id"] = fb_pid
        if fb_tok:
            enc_fb_tok = encrypt_token(fb_tok)
            fb_user_update["fb_access_token"] = enc_fb_tok
            fb_user_update["fb_page_access_token"] = enc_fb_tok
            fb_user_update["facebook_access_token"] = enc_fb_tok
            fb_user_update["facebook_connected"] = True
        if ObjectId.is_valid(owner_str):
            await db["users"].update_one({"_id": owner_oid}, {"$set": fb_user_update})
        if fb_tok:
            enc_fb_tok = encrypt_token(fb_tok)
            fb_conn_set = {
                "user_id": owner_str,
                "platform": "facebook",
                "encrypted_access_token": enc_fb_tok,
                "connected": True,
                "updated_at": now,
            }
            if fb_pid:
                fb_conn_set["fb_page_id"] = fb_pid
                fb_conn_set["account_id"] = fb_pid
            await db["facebook_connections"].update_one(
                {"user_id": owner_str, "platform": "facebook"},
                {"$set": fb_conn_set, "$setOnInsert": {"created_at": now}},
                upsert=True
            )

    # Sync Instagram credentials if non-empty values are provided
    ig_acc = (clean_req.get("ig_account_id") or clean_req.get("instagram_user_id") or "").strip()
    ig_tok = (clean_req.get("ig_access_token") or clean_req.get("instagram_access_token") or "").strip()
    if ig_acc or ig_tok:
        from app.services.instagram_service import encrypt_token
        ig_user_update = {"updated_at": now}
        if ig_acc:
            ig_user_update["ig_account_id"] = ig_acc
            ig_user_update["instagram_business_id"] = ig_acc
            ig_user_update["instagram_user_id"] = ig_acc
        if ig_tok:
            enc_ig_tok = encrypt_token(ig_tok)
            ig_user_update["ig_access_token"] = ig_tok
            ig_user_update["instagram_access_token"] = enc_ig_tok
            ig_user_update["instagram_connected"] = True
        if ObjectId.is_valid(owner_str):
            await db["users"].update_one({"_id": owner_oid}, {"$set": ig_user_update})
        if ig_tok:
            enc_ig_tok = encrypt_token(ig_tok)
            ig_conn_set = {
                "user_id": owner_str,
                "platform": "instagram",
                "encrypted_access_token": enc_ig_tok,
                "connected": True,
                "updated_at": now,
            }
            if ig_acc:
                ig_conn_set["instagram_user_id"] = ig_acc
                ig_conn_set["account_id"] = ig_acc
            await db["instagram_connections"].update_one(
                {"user_id": owner_str, "platform": "instagram"},
                {"$set": ig_conn_set, "$setOnInsert": {"created_at": now}},
                upsert=True
            )

    # Sync LinkedIn credentials to users and linkedin_connections if present
    li_author = clean_req.get("linkedin_author_id")
    li_token = clean_req.get("linkedin_access_token")
    li_connected = clean_req.get("linkedin_connected")
    if li_author is not None or li_token is not None or li_connected is not None:
        user_update = {"updated_at": now}
        if li_author is not None:
            user_update["linkedin_author_id"] = li_author
            li_id = li_author.replace("urn:li:person:", "") if "urn:li:person:" in str(li_author) else li_author
            user_update["linkedinId"] = li_id
            user_update["linkedin_id"] = li_id
        if li_token is not None:
            user_update["linkedin_access_token"] = li_token
        if li_connected is not None:
            user_update["linkedin_connected"] = bool(li_connected)
        if ObjectId.is_valid(owner_str):
            await db["users"].update_one({"_id": owner_oid}, {"$set": user_update})
            
        if li_author or li_token:
            await db["linkedin_connections"].update_one(
                {"user_id": owner_str},
                {"$set": {
                    "user_id": owner_str,
                    "platform": "linkedin",
                    "author_id": li_author or "",
                    "access_token": li_token or "",
                    "connected": bool(li_connected if li_connected is not None else (li_author and li_token)),
                    "updated_at": now,
                }},
                upsert=True
            )
        elif li_connected is False or (li_author == "" and li_token == ""):
            await db["linkedin_connections"].delete_one({"user_id": owner_str})

    doc = await db["businesses"].find_one(query)
    if doc:
        doc["id"] = str(doc.pop("_id"))
    return {
        "success": True,
        "message": "Business updated successfully",
        "data": doc,
        **(doc or {})
    }

def _owner_business_filter(business_id: str, current_user: CurrentUser) -> dict:
    uid = str(current_user["id"])
    return {
        "_id": ObjectId(business_id),
        "$or": [{"owner_id": uid}, {"ownerId": uid}, {"user_id": uid}, {"userId": uid}],
    }

@router.get("/{id}")
async def get_business(id: str, current_user: CurrentUser = Depends(get_current_user)):
    if not ObjectId.is_valid(id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid business ID format")
    db = get_database()
    doc = await db["businesses"].find_one(_owner_business_filter(id, current_user))
    if not doc:
        raise HTTPException(status_code=404, detail="Business not found")
    doc["id"] = str(doc.pop("_id"))
    return {
        "success": True,
        "data": doc
    }


@router.patch("/{id}")
async def update_business(id: str, req: BusinessUpdate, current_user: CurrentUser = Depends(get_current_user)):
    if not ObjectId.is_valid(id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid business ID format")
    db = get_database()
    doc = await db["businesses"].find_one(_owner_business_filter(id, current_user))
    if not doc:
        raise HTTPException(status_code=404, detail="Business not found")

    update_data = req.model_dump(exclude_unset=True)
    if update_data:
        await db["businesses"].update_one(
            {"_id": ObjectId(id)},
            {"$set": update_data}
        )
    
    doc = await db["businesses"].find_one({"_id": ObjectId(id)})
    doc["id"] = str(doc.pop("_id"))
    return {
        "success": True,
        "message": "Business updated successfully",
        "data": doc
    }

@router.delete("/{id}")
async def delete_business(id: str, current_user: CurrentUser = Depends(get_current_user)):
    if not ObjectId.is_valid(id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid business ID format")
    db = get_database()
    result = await db["businesses"].delete_one(_owner_business_filter(id, current_user))
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Business not found")
    return {
        "success": True,
        "message": "Business deleted successfully"
    }