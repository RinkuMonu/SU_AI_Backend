"""Admin Suite endpoints (Users CRUD, Brand Kits, Notifications, Reports) for SU_AI_Backend."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time
from typing import Any, Dict, List, Optional
from uuid import uuid4

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from pymongo.errors import DuplicateKeyError

from app.core.database import get_database
from app.core.security import CurrentUser, require_admin

router = APIRouter()

_ADMIN_CACHE: Dict[str, Any] = {}
_ADMIN_CACHE_TTL_SEC = 30.0


def _get_admin_cache(key: str) -> Any:
    entry = _ADMIN_CACHE.get(key)
    if entry and entry[0] > time.monotonic():
        return entry[1]
    _ADMIN_CACHE.pop(key, None)
    return None


def _set_admin_cache(key: str, value: Any, ttl: float = _ADMIN_CACHE_TTL_SEC) -> Any:
    _ADMIN_CACHE[key] = (time.monotonic() + ttl, value)
    return value


def _clear_admin_cache(prefix: Optional[str] = None) -> None:
    if not prefix:
        _ADMIN_CACHE.clear()
        return
    for k in [k for k in _ADMIN_CACHE if k.startswith(prefix)]:
        _ADMIN_CACHE.pop(k, None)


async def _fetch_users_by_ids(
    db: Any,
    raw_ids: List[str],
    projection: Dict[str, int],
    emails: Optional[List[str]] = None,
) -> tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    obj_ids = [ObjectId(uid) for uid in set(raw_ids) if uid and ObjectId.is_valid(uid)]
    clean_emails = [e.strip().lower() for e in set(emails or []) if e and e.strip()]
    or_clauses: List[Dict[str, Any]] = []
    if obj_ids:
        or_clauses.append({"_id": {"$in": obj_ids}})
    if clean_emails:
        or_clauses.append({"email": {"$in": clean_emails}})
    if not or_clauses:
        return {}, {}
    query = or_clauses[0] if len(or_clauses) == 1 else {"$or": or_clauses}
    docs = await db["users"].find(query, projection).to_list(length=max(50, len(obj_ids) + len(clean_emails)))
    by_id = {str(u["_id"]): u for u in docs if u.get("_id")}
    by_email = {str(u["email"]).lower(): u for u in docs if u.get("email")}
    return by_id, by_email

PLAN_MONTHLY_PRICING: Dict[str, int] = {
    "Free": 0,
    "Pro": 799,
    "Pro Plus": 2999,
    "Business": 4999,
    "Business Premium": 9999,
}

PLAN_QUARTERLY_PRICING: Dict[str, int] = {
    "Free": 0,
    "Pro": 2157,
    "Pro Plus": 8097,
    "Business": 13497,
    "Business Premium": 26997,
}

PLAN_YEARLY_PRICING: Dict[str, int] = {
    "Free": 0,
    "Pro": 7670,
    "Pro Plus": 28790,
    "Business": 47990,
    "Business Premium": 95990,
}

PLAN_CREDITS: Dict[str, int] = {
    "Free": 50,
    "Pro": 350,
    "Pro Plus": 1550,
    "Business": 2550,
    "Business Premium": 5050,
}

DEFAULT_NOTIFICATION_SETTINGS: Dict[str, bool] = {
    "emailAlerts": True,
    "criticalSpikePush": True,
    "billingReceipts": True,
    "securityBlock2FA": True,
    "userAlerts": True,
    "supportAlerts": True,
    "leadAlerts": True,
    "blogAlerts": True,
    "campaignAlerts": True,
    "nightlyDigest": False,
}


def _plan_amount(plan: str, cycle: str) -> int:
    c = (cycle or "Monthly").lower()
    if c == "quarterly":
        return PLAN_QUARTERLY_PRICING.get(plan, 0)
    if c == "yearly":
        return PLAN_YEARLY_PRICING.get(plan, 0)
    return PLAN_MONTHLY_PRICING.get(plan, 0)


def _format_relative_time(dt_val: Any) -> str:
    if not dt_val:
        return "Just now"
    if isinstance(dt_val, str):
        try:
            dt = datetime.fromisoformat(dt_val.replace("Z", "+00:00"))
        except ValueError:
            return dt_val
    elif isinstance(dt_val, datetime):
        dt = dt_val
    else:
        return "Just now"

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    diff_sec = max(0, int((now - dt).total_seconds()))
    if diff_sec < 60:
        return "Just now"
    diff_min = diff_sec // 60
    if diff_min < 60:
        return f"{diff_min} min{'s' if diff_min != 1 else ''} ago"
    diff_hr = diff_min // 60
    if diff_hr < 24:
        return f"{diff_hr} hour{'s' if diff_hr != 1 else ''} ago"
    diff_day = diff_hr // 24
    if diff_day == 1:
        return "Yesterday"
    return f"{diff_day} days ago"


def _is_notification_category_enabled(category: str, settings: Optional[Dict[str, Any]]) -> bool:
    if not settings:
        return True
    cat = (category or "").lower()
    if cat == "billing" and settings.get("billingReceipts") is False:
        return False
    if cat == "security" and settings.get("securityBlock2FA") is False:
        return False
    if cat == "ai engine" and settings.get("criticalSpikePush") is False:
        return False
    if cat == "users" and settings.get("userAlerts") is False:
        return False
    if cat == "support" and settings.get("supportAlerts") is False:
        return False
    if cat == "leads" and settings.get("leadAlerts") is False:
        return False
    if cat == "blog" and settings.get("blogAlerts") is False:
        return False
    if cat == "campaigns" and settings.get("campaignAlerts") is False:
        return False
    return True


async def _create_admin_notification(
    db: Any,
    title: str,
    message: str,
    notif_type: str = "info",
    category: str = "System",
    action_url: Optional[str] = None,
) -> None:
    try:
        settings_doc = await db["admin_notification_settings"].find_one({"key": "default"})
        if not _is_notification_category_enabled(category, (settings_doc or {}).get("settings")):
            return
        now = datetime.now(timezone.utc)
        await db["admin_notifications"].insert_one(
            {
                "id": f"notif-{int(now.timestamp() * 1000)}-{uuid4().hex[:5]}",
                "title": title,
                "message": message,
                "type": notif_type,
                "category": category,
                "timestamp": "Just now",
                "read": False,
                "pinned": False,
                "actionUrl": action_url,
                "createdAt": now,
            }
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 1. Admin Users CRUD (POST / PATCH / DELETE)
# ---------------------------------------------------------------------------


@router.post("/users", status_code=status.HTTP_201_CREATED)
async def admin_create_user(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()

    business_name = str(body.get("businessName") or "").strip()
    owner_name = str(body.get("ownerName") or "").strip()
    email = str(body.get("email") or "").strip().lower()
    phone = str(body.get("phone") or "").strip()
    role = "influencer" if body.get("role") == "influencer" else "businessman"
    plan = str(body.get("plan") or "Pro").strip() or "Pro"
    cycle = body.get("billingCycle") if body.get("billingCycle") in ("Monthly", "Quarterly", "Yearly") else "Monthly"
    user_status = body.get("status") if body.get("status") in ("active", "inactive", "suspended") else "active"

    if not business_name or not owner_name or not email or not phone:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Business name, owner name, email, and phone are required",
        )

    users_col = db["users"]
    existing = await users_col.find_one(
        {"$or": [{"email": email}, {"phone_number": phone}, {"phone": phone}]}
    )
    if existing:
        is_email_dup = str(existing.get("email") or "").lower() == email
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "An account with this email already exists"
                if is_email_dup
                else "An account with this phone number already exists"
            ),
        )

    parts = owner_name.split()
    first_name = parts[0] if parts else owner_name
    last_name = " ".join(parts[1:]) if len(parts) > 1 else ""
    now = datetime.now(timezone.utc)
    credits_total = int(body.get("aiCreditsTotal") or PLAN_CREDITS.get(plan, 350))

    doc = {
        "businessName": business_name,
        "business_name": business_name,
        "fullName": owner_name,
        "name": owner_name,
        "firstName": first_name,
        "lastName": last_name,
        "email": email,
        "phone": phone,
        "phone_number": phone,
        "role": role,
        "accountType": role,
        "plan": plan,
        "subscription_plan": plan,
        "billing_cycle": cycle,
        "plan_amount": _plan_amount(plan, cycle),
        "status": user_status,
        "is_active": user_status == "active",
        "credits_used": 0,
        "credits_total": credits_total,
        "social_connections_count": int(body.get("socialAccountsConnected") or 0),
        "email_verified": False,
        "phone_verified": False,
        "authProviders": ["admin_created"],
        "created_at": now,
        "updated_at": now,
    }

    try:
        res = await users_col.insert_one(doc)
    except DuplicateKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email or phone number already exists",
        ) from exc

    doc["id"] = str(res.inserted_id)
    doc.pop("_id", None)

    await _create_admin_notification(
        db,
        title=f"New {'Influencer' if role == 'influencer' else 'Business'} Account Created",
        message=f"{business_name} ({owner_name}) registered on the {plan} plan.",
        notif_type="success",
        category="Users",
        action_url="/dashboard/users",
    )
    return {"user": doc}


@router.patch("/users")
async def admin_update_user(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    user_id = str(body.get("id") or "").strip()
    if not user_id:
        raise HTTPException(status_code=400, detail="User ID is required")

    business_name = str(body.get("businessName") or "").strip()
    owner_name = str(body.get("ownerName") or "").strip()
    if not business_name or not owner_name:
        raise HTTPException(status_code=400, detail="Account / Brand name and Owner / Creator name are required")

    users_col = db["users"]
    id_query: Dict[str, Any] = (
        {"$or": [{"_id": ObjectId(user_id)}, {"_id": user_id}]}
        if ObjectId.is_valid(user_id)
        else {"_id": user_id}
    )
    existing = await users_col.find_one(id_query)
    if not existing:
        raise HTTPException(status_code=404, detail="User not found")

    email = str(body.get("email") or "").strip().lower()
    phone = str(body.get("phone") or "").strip()
    conflict_conds: List[Dict[str, Any]] = []
    if email and email != "no email":
        conflict_conds.append({"email": email})
    if phone and phone != "Not provided":
        conflict_conds.extend([{"phone_number": phone}, {"phone": phone}])

    if conflict_conds:
        conflict = await users_col.find_one({"_id": {"$ne": existing["_id"]}, "$or": conflict_conds})
        if conflict:
            is_email_dup = email and str(conflict.get("email") or "").lower() == email
            raise HTTPException(
                status_code=409,
                detail=(
                    "Another account with this email already exists"
                    if is_email_dup
                    else "Another account with this phone number already exists"
                ),
            )

    role = body.get("role") if body.get("role") in ("businessman", "influencer", "admin") else "businessman"
    plan = str(body.get("plan") or "Pro").strip() or "Pro"
    cycle = body.get("billingCycle") if body.get("billingCycle") in ("Monthly", "Quarterly", "Yearly") else "Monthly"
    user_status = body.get("status") if body.get("status") in ("active", "inactive", "suspended") else "active"
    parts = owner_name.split()

    update_fields: Dict[str, Any] = {
        "businessName": business_name,
        "business_name": business_name,
        "fullName": owner_name,
        "name": owner_name,
        "firstName": parts[0] if parts else owner_name,
        "lastName": " ".join(parts[1:]) if len(parts) > 1 else "",
        "role": role,
        "accountType": role,
        "plan": plan,
        "subscription_plan": plan,
        "billing_cycle": cycle,
        "plan_amount": _plan_amount(plan, cycle),
        "status": user_status,
        "is_active": user_status == "active",
        "credits_total": int(body.get("aiCreditsTotal") or PLAN_CREDITS.get(plan, 350)),
        "updated_at": datetime.now(timezone.utc),
    }
    if email and email != "no email":
        update_fields["email"] = email
    if phone and phone != "Not provided":
        update_fields["phone"] = phone
        update_fields["phone_number"] = phone

    await users_col.update_one({"_id": existing["_id"]}, {"$set": update_fields})
    updated = await users_col.find_one({"_id": existing["_id"]}, {"hashed_password": 0})
    if updated:
        updated["id"] = str(updated.pop("_id"))

    await _create_admin_notification(
        db,
        title="Account Suspended" if user_status == "suspended" else "Account Updated",
        message=f"{business_name} ({role}) updated — Status: {user_status}, Plan: {plan}.",
        notif_type="warning" if user_status == "suspended" else "info",
        category="Users",
        action_url="/dashboard/users",
    )
    return {"user": updated}


@router.delete("/users")
async def admin_delete_user(
    id: str = Query(...),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    users_col = db["users"]
    id_query: Dict[str, Any] = (
        {"$or": [{"_id": ObjectId(id)}, {"_id": id}]}
        if ObjectId.is_valid(id)
        else {"_id": id}
    )
    res = await users_col.delete_one(id_query)
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Account not found")

    await _create_admin_notification(
        db,
        title="Account Deleted",
        message=f"Account ID {id} was permanently removed from MongoDB.",
        notif_type="alert",
        category="Users",
        action_url="/dashboard/users",
    )
    return {"deleted": True, "id": id}


# ---------------------------------------------------------------------------
# 2. Admin Brand Kits CRUD
# ---------------------------------------------------------------------------


@router.get("/brand-kits")
async def admin_list_brand_kits(
    page: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1, le=200),
    search: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    industry: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    docs = _get_admin_cache("brand_kits_all")
    if docs is None:
        raw_docs = await db["brand_kits"].find({}).sort([("updated_at", -1), ("created_at", -1)]).to_list(length=500)
        def _clean_bk(obj: Any) -> Any:
            if isinstance(obj, ObjectId):
                return str(obj)
            if isinstance(obj, dict):
                return {k: _clean_bk(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_clean_bk(v) for v in obj]
            if isinstance(obj, str) and obj.startswith("data:image/") and len(obj) > 16000:
                return None
            return obj

        cleaned_docs = []
        for d in raw_docs:
            d["id"] = str(d.pop("_id"))
            cleaned_docs.append(_clean_bk(d))
        docs = _set_admin_cache("brand_kits_all", cleaned_docs)

    def _kit_status(d: Dict[str, Any]) -> str:
        comp = d.get("completion_percentage")
        s = d.get("status")
        bks = d.get("brand_kit_status")
        if s == "Complete" or d.get("brand_kit_completed") is True or bks == "completed" or comp == 100:
            return "Complete"
        if s == "In Progress" or bks == "in_progress" or (isinstance(comp, (int, float)) and comp > 20):
            return "In Progress"
        return "Draft"

    stats = {
        "totalKits": len(docs),
        "completeCount": sum(1 for d in docs if _kit_status(d) == "Complete"),
        "inProgressCount": sum(1 for d in docs if _kit_status(d) == "In Progress"),
        "draftCount": sum(1 for d in docs if _kit_status(d) == "Draft"),
    }

    filtered = docs
    if status_filter and status_filter != "All":
        filtered = [d for d in filtered if _kit_status(d) == status_filter]
    if industry and industry != "All":
        filtered = [
            d for d in filtered
            if str(d.get("industry") or d.get("business_category") or d.get("business_type") or "") == industry
        ]
    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            d for d in filtered
            if (
                q in str(d.get("businessName") or d.get("business_name") or d.get("brand_name") or "").lower()
                or q in str(d.get("userName") or d.get("owner_name") or "").lower()
                or q in str(d.get("tradeName") or d.get("brand_name") or "").lower()
                or q in str(d.get("industry") or d.get("business_category") or "").lower()
            )
        ]

    total = len(filtered)
    if page is not None or limit is not None:
        p = page or 1
        lim = limit or 9
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        paged_docs = filtered[start : start + lim]
    else:
        safe_p = 1
        lim = total
        total_pages = 1
        paged_docs = filtered

    return {
        "brandKits": paged_docs,
        "total": total,
        "page": safe_p,
        "limit": lim,
        "totalPages": total_pages,
        "stats": stats,
    }


@router.post("/brand-kits", status_code=status.HTTP_201_CREATED)
async def admin_create_brand_kit(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    if not str(body.get("businessName") or "").strip():
        raise HTTPException(status_code=400, detail="Business Name is required")

    now = datetime.now(timezone.utc)
    doc = {**body, "created_at": now, "updated_at": now}
    doc.pop("id", None)
    res = await db["brand_kits"].insert_one(doc)
    doc["id"] = str(res.inserted_id)
    doc.pop("_id", None)
    return {"brandKit": doc}


@router.patch("/brand-kits")
async def admin_update_brand_kit(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    kit_id = str(body.get("id") or "").strip()
    if not kit_id:
        raise HTTPException(status_code=400, detail="Brand Kit ID is required")

    col = db["brand_kits"]
    id_query: Dict[str, Any] = (
        {"$or": [{"_id": ObjectId(kit_id)}, {"_id": kit_id}, {"id": kit_id}]}
        if ObjectId.is_valid(kit_id)
        else {"$or": [{"_id": kit_id}, {"id": kit_id}]}
    )
    existing = await col.find_one(id_query)
    update_fields = {**body, "updated_at": datetime.now(timezone.utc)}
    update_fields.pop("_id", None)

    if not existing:
        update_fields["created_at"] = datetime.now(timezone.utc)
        res = await col.insert_one(update_fields)
        update_fields["id"] = str(res.inserted_id)
        update_fields.pop("_id", None)
        return {"brandKit": update_fields}

    await col.update_one({"_id": existing["_id"]}, {"$set": update_fields})
    updated = await col.find_one({"_id": existing["_id"]})
    if updated:
        updated["id"] = str(updated.pop("_id"))
    return {"brandKit": updated}


@router.delete("/brand-kits")
async def admin_delete_brand_kit(
    id: str = Query(...),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    id_query: Dict[str, Any] = (
        {"$or": [{"_id": ObjectId(id)}, {"_id": id}, {"id": id}]}
        if ObjectId.is_valid(id)
        else {"$or": [{"_id": id}, {"id": id}]}
    )
    await db["brand_kits"].delete_one(id_query)
    return {"deleted": True, "id": id}


# ---------------------------------------------------------------------------
# 3. Admin Notifications & Preferences
# ---------------------------------------------------------------------------


@router.get("/notifications")
async def admin_get_notifications(
    page: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1, le=200),
    search: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    docs = await db["admin_notifications"].find({}).sort("createdAt", -1).to_list(length=200)
    settings_doc = await db["admin_notification_settings"].find_one({"key": "default"})
    merged_settings = {**DEFAULT_NOTIFICATION_SETTINGS, **((settings_doc or {}).get("settings") or {})}

    items = []
    for d in docs:
        cat = d.get("category") or "System"
        if not _is_notification_category_enabled(cat, merged_settings):
            continue
        raw_ca = d.get("createdAt")
        if isinstance(raw_ca, datetime):
            ca_iso = (raw_ca.replace(tzinfo=timezone.utc) if raw_ca.tzinfo is None else raw_ca).isoformat()
        elif isinstance(raw_ca, str):
            ca_iso = raw_ca
        else:
            ca_iso = None
        items.append(
            {
                "id": str(d.get("id") or d.get("_id")),
                "title": d.get("title"),
                "message": d.get("message"),
                "type": d.get("type") or "info",
                "category": cat,
                "timestamp": _format_relative_time(raw_ca) if raw_ca else (d.get("timestamp") or "Just now"),
                "createdAt": ca_iso,
                "read": bool(d.get("read")),
                "pinned": bool(d.get("pinned")),
                "actionUrl": d.get("actionUrl"),
            }
        )

    unread_count = sum(1 for n in items if not n["read"])
    security_count = sum(1 for n in items if str(n.get("category") or "").lower() == "security")
    total_count = len(items)

    filtered = sorted(items, key=lambda x: not x["pinned"])
    if category and category != "all":
        if category == "unread":
            filtered = [n for n in filtered if not n["read"]]
        else:
            filtered = [n for n in filtered if str(n.get("category") or "").lower() == category.lower()]
    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            n for n in filtered
            if (
                q in str(n.get("title") or "").lower()
                or q in str(n.get("message") or "").lower()
                or q in str(n.get("category") or "").lower()
            )
        ]

    total = len(filtered)
    if page is not None or limit is not None:
        p = page or 1
        lim = limit or 8
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        paged_items = filtered[start : start + lim]
    else:
        safe_p = 1
        lim = total
        total_pages = 1
        paged_items = filtered

    return {
        "notifications": paged_items,
        "settings": merged_settings,
        "unreadCount": unread_count,
        "totalCount": total_count,
        "securityCount": security_count,
        "total": total,
        "page": safe_p,
        "limit": lim,
        "totalPages": total_pages,
    }


@router.patch("/notifications")
async def admin_patch_notifications(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    action = str(body.get("action") or "")
    col = db["admin_notifications"]

    if action == "markRead" and body.get("id"):
        await col.update_one({"id": str(body["id"])}, {"$set": {"read": True}})
        return {"success": True}
    if action == "markAllRead":
        await col.update_many({}, {"$set": {"read": True}})
        return {"success": True}
    if action == "togglePin" and body.get("id"):
        existing = await col.find_one({"id": str(body["id"])})
        if existing:
            await col.update_one({"id": str(body["id"])}, {"$set": {"pinned": not bool(existing.get("pinned"))}})
        return {"success": True}
    if action == "saveSettings" and body.get("settings"):
        await db["admin_notification_settings"].update_one(
            {"key": "default"},
            {"$set": {"key": "default", "settings": body["settings"], "updatedAt": datetime.now(timezone.utc)}},
            upsert=True,
        )
        return {"success": True}
    raise HTTPException(status_code=400, detail="Unknown action")


@router.delete("/notifications")
async def admin_delete_notifications(
    id: Optional[str] = Query(None),
    clearRead: Optional[bool] = Query(False),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    col = db["admin_notifications"]
    if clearRead:
        await col.delete_many({"read": True})
        return {"success": True}
    if id:
        await col.delete_one({"id": id})
        return {"success": True}
    raise HTTPException(status_code=400, detail="id or clearRead=true is required")


USER_NOTIFICATION_MESSAGE_TYPES: Dict[str, str] = {
    "general": "General Announcement",
    "offers": "Offers & Deals",
    "discount": "Discount / Promo Code",
    "subscription": "Subscription & Billing",
    "new_feature": "New Feature / Update",
    "credits": "Credits & Wallet",
    "warning": "Account / Warning",
    "maintenance": "System / Maintenance",
}

USER_NOTIFICATION_MODULES: Dict[str, Dict[str, str]] = {
    "all": {"label": "All / General Platform", "action_url": ""},
    "ppt_maker": {"label": "PPT Maker", "action_url": "/ppt-maker"},
    "photo_studio": {"label": "AI Photo Studio / Photoshoot", "action_url": "/ai-photoshoot"},
    "ai_content": {"label": "AI Content & Copywriter", "action_url": "/ai-post"},
    "blog": {"label": "Blog & SEO Writer", "action_url": "/content"},
    "website_builder": {"label": "Website Builder / Storefront", "action_url": "/website-builder"},
    "campaigns": {"label": "Marketing Campaigns", "action_url": "/campaigns"},
    "influencers": {"label": "Influencer Hub", "action_url": "/influencers"},
    "billing": {"label": "Subscription Plans & Billing", "action_url": "/subscription"},
    "credits": {"label": "Credits & Wallet", "action_url": "/subscription/credits"},
    "support": {"label": "Support & Tickets", "action_url": "/support"},
}


@router.post("/notifications/send")
async def admin_send_user_notification(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    """Send a targeted or broadcast notification from Admin to users (stored in user_notifications)."""
    db = get_database()
    body = await request.json()

    target = str(body.get("target") or "single_user").strip().lower()
    user_id = str(body.get("userId") or body.get("user_id") or "").strip()
    message_type = str(body.get("messageType") or body.get("type") or "general").strip().lower()
    module = str(body.get("module") or "all").strip().lower()
    raw_title = str(body.get("title") or "").strip()
    message = str(body.get("message") or "").strip()
    raw_action_url = str(body.get("actionUrl") or body.get("action_url") or "").strip()

    if not message:
        raise HTTPException(status_code=400, detail="Notification message is required")
    if len(message) > 1000:
        raise HTTPException(status_code=400, detail="Notification message must be 1000 characters or less")

    type_label = USER_NOTIFICATION_MESSAGE_TYPES.get(message_type, message_type.replace("_", " ").title())
    module_info = USER_NOTIFICATION_MODULES.get(module, {"label": module.replace("_", " ").title(), "action_url": "/dashboard"})
    module_label = module_info["label"]
    action_url = raw_action_url or module_info["action_url"]

    if raw_title:
        title = raw_title[:180]
    elif module == "all":
        title = type_label
    else:
        title = f"{type_label} — {module_label}"

    # Resolve recipient user documents
    recipient_docs: List[Dict[str, Any]] = []
    target_user_name: Optional[str] = None

    if target == "single_user":
        if not user_id:
            raise HTTPException(status_code=400, detail="userId is required when target is single_user")
        user_query: Dict[str, Any] = {"_id": ObjectId(user_id)} if ObjectId.is_valid(user_id) else {"_id": user_id}
        user_doc = await db["users"].find_one(
            user_query,
            {"_id": 1, "name": 1, "fullName": 1, "businessName": 1, "business_name": 1, "email": 1, "role": 1},
        )
        if not user_doc:
            raise HTTPException(status_code=404, detail="Target user not found")
        recipient_docs = [user_doc]
        target_user_name = (
            user_doc.get("businessName")
            or user_doc.get("business_name")
            or user_doc.get("fullName")
            or user_doc.get("name")
            or user_doc.get("email")
            or user_id
        )
    elif target == "all_users":
        recipient_docs = await db["users"].find(
            {"role": {"$nin": ["admin", "super_admin", "administrator"]}},
            {"_id": 1},
        ).to_list(length=5000)
    elif target == "businessmen":
        recipient_docs = await db["users"].find(
            {"role": {"$nin": ["admin", "super_admin", "administrator", "influencer", "creator"]}},
            {"_id": 1},
        ).to_list(length=5000)
    elif target == "influencers":
        recipient_docs = await db["users"].find(
            {"$or": [{"role": {"$in": ["influencer", "creator"]}}, {"accountType": {"$in": ["influencer", "creator"]}}]},
            {"_id": 1},
        ).to_list(length=5000)
    else:
        raise HTTPException(status_code=400, detail="Invalid target audience")

    if not recipient_docs:
        raise HTTPException(status_code=404, detail="No matching recipient users found")

    now = datetime.now(timezone.utc)
    batch_id = f"batch-{uuid4().hex[:12]}"
    meta = {
        "module": module,
        "module_label": module_label,
        "message_type": message_type,
        "message_type_label": type_label,
        "sent_by": str(current_user.id),
        "audience": target,
        "campaign_batch_id": batch_id,
    }

    user_notif_docs = [
        {
            "user_id": str(u["_id"]),
            "type": message_type,
            "title": title,
            "message": message,
            "is_read": False,
            "action_url": action_url,
            "meta": meta,
            "created_at": now,
            "read_at": None,
        }
        for u in recipient_docs
    ]

    if user_notif_docs:
        await db["user_notifications"].insert_many(user_notif_docs)

    sent_record = {
        "id": batch_id,
        "batchId": batch_id,
        "target": target,
        "targetUserId": user_id if target == "single_user" else None,
        "targetUserName": target_user_name,
        "messageType": message_type,
        "messageTypeLabel": type_label,
        "module": module,
        "moduleLabel": module_label,
        "title": title,
        "message": message,
        "actionUrl": action_url,
        "recipientCount": len(user_notif_docs),
        "sentBy": str(current_user.id),
        "createdAt": now,
    }
    await db["admin_sent_notifications"].insert_one(sent_record)

    return {
        "success": True,
        "batchId": batch_id,
        "recipientCount": len(user_notif_docs),
        "notification": {
            "id": batch_id,
            "target": target,
            "targetUserId": sent_record["targetUserId"],
            "targetUserName": target_user_name,
            "messageType": message_type,
            "messageTypeLabel": type_label,
            "module": module,
            "moduleLabel": module_label,
            "title": title,
            "message": message,
            "actionUrl": action_url,
            "recipientCount": len(user_notif_docs),
            "timestamp": "Just now",
            "createdAt": now.isoformat(),
        },
    }


@router.get("/notifications/sent")
async def admin_list_sent_notifications(
    userId: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    """List admin-dispatched notifications, optionally filtered for a specific userId."""
    db = get_database()
    items: List[Dict[str, Any]] = []

    if userId:
        docs = (
            await db["user_notifications"]
            .find({"user_id": userId, "meta.sent_by": {"$exists": True}})
            .sort("created_at", -1)
            .to_list(length=limit)
        )
        for d in docs:
            meta = d.get("meta") or {}
            raw_ca = d.get("created_at")
            ca_iso = (
                (raw_ca.replace(tzinfo=timezone.utc) if raw_ca.tzinfo is None else raw_ca).isoformat()
                if isinstance(raw_ca, datetime)
                else (raw_ca if isinstance(raw_ca, str) else None)
            )
            msg_type = str(meta.get("message_type") or d.get("type") or "general")
            mod = str(meta.get("module") or "all")
            items.append(
                {
                    "id": str(d.get("_id")),
                    "userId": d.get("user_id"),
                    "messageType": msg_type,
                    "messageTypeLabel": meta.get("message_type_label") or USER_NOTIFICATION_MESSAGE_TYPES.get(msg_type, msg_type.title()),
                    "module": mod,
                    "moduleLabel": meta.get("module_label") or USER_NOTIFICATION_MODULES.get(mod, {}).get("label", mod.title()),
                    "title": d.get("title") or "",
                    "message": d.get("message") or "",
                    "actionUrl": d.get("action_url"),
                    "isRead": bool(d.get("is_read", False)),
                    "audience": meta.get("audience") or "single_user",
                    "timestamp": _format_relative_time(raw_ca) if raw_ca else "Just now",
                    "createdAt": ca_iso,
                }
            )
        return {"notifications": items, "total": len(items)}

    docs = await db["admin_sent_notifications"].find({}).sort("createdAt", -1).to_list(length=limit)
    for d in docs:
        raw_ca = d.get("createdAt")
        ca_iso = (
            (raw_ca.replace(tzinfo=timezone.utc) if raw_ca.tzinfo is None else raw_ca).isoformat()
            if isinstance(raw_ca, datetime)
            else (raw_ca if isinstance(raw_ca, str) else None)
        )
        items.append(
            {
                "id": str(d.get("id") or d.get("_id")),
                "batchId": d.get("batchId"),
                "target": d.get("target") or "single_user",
                "targetUserId": d.get("targetUserId"),
                "targetUserName": d.get("targetUserName"),
                "messageType": d.get("messageType") or "general",
                "messageTypeLabel": d.get("messageTypeLabel") or "General Announcement",
                "module": d.get("module") or "all",
                "moduleLabel": d.get("moduleLabel") or "All / General Platform",
                "title": d.get("title") or "",
                "message": d.get("message") or "",
                "actionUrl": d.get("actionUrl"),
                "recipientCount": int(d.get("recipientCount") or 0),
                "timestamp": _format_relative_time(raw_ca) if raw_ca else "Just now",
                "createdAt": ca_iso,
            }
        )
    return {"notifications": items, "total": len(items)}


# ---------------------------------------------------------------------------
# 4. Admin Reports & Analytics Aggregation
# ---------------------------------------------------------------------------


@router.get("/reports")
async def admin_reports_analytics(
    range: str = Query("Last 30 Days"),
    category: str = Query("Overview"),
    startDate: Optional[str] = Query(None),
    endDate: Optional[str] = Query(None),
    focus: str = Query("revenue"),
    role: str = Query("all"),
    plan: str = Query("all"),
    download: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    now = datetime.now(timezone.utc)
    end = now.replace(hour=23, minute=59, second=59, microsecond=999000)
    norm_range = range.strip().lower()

    if norm_range == "last 7 days":
        start = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
    elif norm_range == "last 90 days":
        start = (now - timedelta(days=89)).replace(hour=0, minute=0, second=0, microsecond=0)
    elif norm_range == "this financial year":
        fy_year = now.year if now.month >= 4 else now.year - 1
        start = datetime(fy_year, 4, 1, tzinfo=timezone.utc)
    else:
        start = (now - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)

    if category == "Custom Reports" and (startDate or endDate):
        if startDate:
            start = datetime.fromisoformat(f"{startDate}T00:00:00+00:00")
        if endDate:
            end = datetime.fromisoformat(f"{endDate}T23:59:59+00:00")

    users = await db["users"].find(
        {},
        {"plan": 1, "subscription_plan": 1, "role": 1, "accountType": 1, "status": 1, "is_active": 1, "created_at": 1},
    ).to_list(length=2000)

    if category == "Custom Reports":
        filtered_users = []
        for u in users:
            if role.lower() != "all":
                raw_role = str(u.get("role") or u.get("accountType") or "").lower()
                norm_role = "influencer" if raw_role in ("influencer", "creator") else "businessman"
                if norm_role != role.lower():
                    continue
            if plan.lower() != "all":
                u_plan = str(u.get("plan") or u.get("subscription_plan") or "Free").lower()
                if u_plan != plan.lower():
                    continue
            filtered_users.append(u)
    else:
        filtered_users = users

    plan_counts: Dict[str, int] = {}
    active_subs = 0
    for u in filtered_users:
        raw_p = str(u.get("plan") or u.get("subscription_plan") or "Free").strip() or "Free"
        p = raw_p.title()
        plan_counts[p] = plan_counts.get(p, 0) + 1
        if u.get("status") != "suspended" and u.get("is_active") is not False and p.lower() != "free":
            active_subs += 1

    total_plan_rev = sum(cnt * PLAN_MONTHLY_PRICING.get(p, 0) for p, cnt in plan_counts.items())
    top_plans = sorted(
        [
            {
                "title": f"{p} Plan",
                "revenue": f"₹{(cnt * PLAN_MONTHLY_PRICING.get(p, 0)):,}",
                "growth": f"{round(((cnt * PLAN_MONTHLY_PRICING.get(p, 0)) / max(1, total_plan_rev)) * 100, 1)}% share",
                "users": f"{cnt:,} subscribers",
                "rawRev": cnt * PLAN_MONTHLY_PRICING.get(p, 0),
            }
            for p, cnt in plan_counts.items()
        ],
        key=lambda x: x["rawRev"],
        reverse=True,
    )[:4]

    txs = await db["payment_transactions"].find({}).to_list(length=2000)
    if category == "Custom Reports" and plan.lower() != "all":
        txs = [t for t in txs if plan.lower() in str(t.get("plan_name") or t.get("plan") or "").lower()]

    def _parse_dt(val: Any) -> Optional[datetime]:
        if isinstance(val, datetime):
            return val.replace(tzinfo=timezone.utc) if val.tzinfo is None else val
        if isinstance(val, str):
            try:
                dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
                return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
            except ValueError:
                return None
        return None

    paid_statuses = ("paid", "success", "captured", "completed")
    paid_in_range = [
        t for t in txs
        if str(t.get("status") or "paid").lower() in paid_statuses
        and (dt := _parse_dt(t.get("created_at") or t.get("date"))) is not None
        and start <= dt <= end
    ]
    total_revenue = sum(int(t.get("amount") or 0) for t in paid_in_range)

    span = end - start
    prev_end = start - timedelta(milliseconds=1)
    prev_start = prev_end - span
    prev_paid = [
        t for t in txs
        if str(t.get("status") or "paid").lower() in paid_statuses
        and (dt := _parse_dt(t.get("created_at") or t.get("date"))) is not None
        and prev_start <= dt <= prev_end
    ]
    prev_revenue = sum(int(t.get("amount") or 0) for t in prev_paid)
    cur_users_new = sum(1 for u in filtered_users if (dt := _parse_dt(u.get("created_at"))) is not None and start <= dt <= end)
    prev_users_new = sum(1 for u in filtered_users if (dt := _parse_dt(u.get("created_at"))) is not None and prev_start <= dt <= prev_end)

    def _fmt_trend(cur: int, prv: int) -> str:
        if prv == 0:
            return "0%" if cur == 0 else "↑ 100%"
        pct = round(((cur - prv) / prv) * 100, 1)
        arrow = "↑" if pct >= 0 else "↓"
        return f"{arrow} {abs(pct)}%"

    users_trend = _fmt_trend(cur_users_new, prev_users_new)
    revenue_trend = _fmt_trend(total_revenue, prev_revenue)
    subs_trend = _fmt_trend(active_subs, max(0, active_subs - cur_users_new))
    mrr_trend = revenue_trend

    is_user_cat = category == "User Reports" or (category == "Custom Reports" and focus.lower() == "users")
    is_sub_cat = category == "Subscription Reports" or (category == "Custom Reports" and focus.lower() == "subscriptions")
    is_currency = not is_user_cat and not is_sub_cat

    chart_meta = (
        {"title": "Custom User Report" if category == "Custom Reports" else "User Growth Overview", "primaryLabel": "Total Users", "secondaryLabel": "New Signups", "isCurrency": False}
        if is_user_cat
        else {"title": "Custom Subscription Report" if category == "Custom Reports" else "Subscriptions Overview", "primaryLabel": "Paid Subscribers", "secondaryLabel": "New Paid", "isCurrency": False}
        if is_sub_cat
        else {"title": "Revenue & Settlement Overview" if category == "Revenue Reports" else ("Custom Revenue Report" if category == "Custom Reports" else "Revenue Overview"), "primaryLabel": "Revenue", "secondaryLabel": "Monthly Revenue", "isCurrency": True}
    )

    bucket_count = 6
    total_sec = max(1.0, (end - start).total_seconds())
    step_sec = total_sec / bucket_count
    chart_data = []
    cum_rev = 0
    for idx in __import__("builtins").range(bucket_count):
        b_start = start + timedelta(seconds=idx * step_sec)
        b_end = start + timedelta(seconds=(idx + 1) * step_sec)
        label = b_end.strftime("%b %d")
        if is_user_cat:
            cum_u = sum(1 for u in filtered_users if (dt := _parse_dt(u.get("created_at"))) is None or dt <= b_end)
            new_u = sum(1 for u in filtered_users if (dt := _parse_dt(u.get("created_at"))) is not None and b_start <= dt <= b_end)
            chart_data.append({"date": label, "revenue": cum_u, "mrr": new_u, "revenueFormatted": f"{cum_u:,} users", "mrrFormatted": f"{new_u:,} new"})
        elif is_sub_cat:
            def _is_paid(u: Dict[str, Any]) -> bool:
                p = str(u.get("plan") or u.get("subscription_plan") or "Free").lower()
                return u.get("status") != "suspended" and u.get("is_active") is not False and p != "free"
            cum_s = sum(1 for u in filtered_users if _is_paid(u) and ((dt := _parse_dt(u.get("created_at"))) is None or dt <= b_end))
            new_s = sum(1 for u in filtered_users if _is_paid(u) and (dt := _parse_dt(u.get("created_at"))) is not None and b_start <= dt <= b_end)
            chart_data.append({"date": label, "revenue": cum_s, "mrr": new_s, "revenueFormatted": f"{cum_s:,} active", "mrrFormatted": f"{new_s:,} new"})
        else:
            b_sum = sum(int(t.get("amount") or 0) for t in paid_in_range if (dt := _parse_dt(t.get("created_at") or t.get("date"))) is not None and b_start <= dt <= b_end)
            cum_rev += b_sum
            mrr_slice = int(b_sum * 0.45)
            chart_data.append({"date": label, "revenue": cum_rev, "mrr": mrr_slice, "revenueFormatted": f"₹{cum_rev:,}", "mrrFormatted": f"₹{mrr_slice:,}"})

    raw_peak = max([max(p["revenue"], p["mrr"]) for p in chart_data] + [1000 if is_currency else 4])
    max_val = ((int(raw_peak * 1.25) + 999) // 1000) * 1000 if is_currency else max(4, ((int(raw_peak * 1.25) + 3) // 4) * 4)

    if download:
        csv_lines = ["Date,Primary,Secondary"] + [f'"{p["date"]}",{p["revenue"]},{p["mrr"]}' for p in chart_data]
        return PlainTextResponse("\n".join(csv_lines), media_type="text/csv")

    return {
        "range": range,
        "category": category,
        "kpis": {
            "totalUsers": f"{len(filtered_users):,}",
            "usersTrend": users_trend,
            "totalRevenue": f"₹{total_revenue:,}",
            "revenueTrend": revenue_trend,
            "activeSubscriptions": f"{active_subs:,}",
            "subsTrend": subs_trend,
            "monthlyRevenue": f"₹{total_revenue:,}",
            "mrrTrend": mrr_trend,
        },
        "maxRevenueVal": max_val,
        "chartMeta": chart_meta,
        "chartData": chart_data,
        "topPlans": top_plans,
    }


# ---------------------------------------------------------------------------
# 5. Admin Payment & Billing Management (GET / PATCH)
# ---------------------------------------------------------------------------

DEFAULT_BILLING_PLANS: List[Dict[str, Any]] = [
    {
        "id": "plan-basic",
        "planNumber": "PLAN 1",
        "bonusBadge": "300 monthly + 50 signup bonus",
        "name": "Pro",
        "price": 799,
        "period": "/month",
        "description": "Essential AI tools and monthly credits for growing businesses.",
        "features": [
            "300 monthly credits",
            "50 signup bonus credits (one time)",
            "Standard AI generation & templates",
        ],
        "highlighted": False,
    },
    {
        "id": "plan-pro",
        "planNumber": "PLAN 2",
        "bonusBadge": "1,500 monthly + 50 signup bonus",
        "name": "Pro Plus",
        "price": 2999,
        "period": "/month",
        "description": "Our most popular plan for scaling merchants & creators.",
        "features": [
            "1,500 monthly credits",
            "50 signup bonus credits (one time)",
            "Business analytics, CRM and AI intelligence",
            "Priority Cashfree UPI AutoPay",
        ],
        "highlighted": True,
    },
    {
        "id": "plan-business",
        "planNumber": "PLAN 3",
        "bonusBadge": "2,500 monthly + 50 signup bonus",
        "name": "Business",
        "price": 4999,
        "period": "/month",
        "description": "Everything in Pro, with the complete business service suite.",
        "features": [
            "2,500 monthly credits",
            "50 signup bonus credits (one time)",
            "Complete AI creation and business intelligence suite",
            "Dedicated Tax & B2B GST Invoicing",
        ],
        "highlighted": False,
    },
]


def _format_axis_currency(val: int) -> str:
    if val <= 0:
        return "₹0"
    if val >= 100000:
        lakh = val / 100000
        return f"₹{lakh:.1f}L".replace(".0L", "L")
    if val >= 1000:
        return f"₹{val // 1000}K"
    return f"₹{val}"


def _build_revenue_dataset(buckets: List[Dict[str, Any]]) -> Dict[str, Any]:
    raw_peak = max([b["value"] for b in buckets] + [1000])
    y_max = max(1000, ((int(raw_peak * 1.25) + 999) // 1000) * 1000)
    y_labels = [
        _format_axis_currency(y_max),
        _format_axis_currency(int(y_max * 0.66)),
        _format_axis_currency(int(y_max * 0.33)),
        "₹0",
    ]
    return {
        "yMax": y_max,
        "yLabels": y_labels,
        "defaultActiveIndex": max(0, len(buckets) - 1),
        "points": buckets,
    }


@router.get("/billing")
async def admin_get_billing(
    range_param: str = Query("This Month", alias="range"),
    startDate: Optional[str] = Query(None),
    endDate: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    now = datetime.now(timezone.utc)
    norm_range = range_param.strip().lower()

    def _parse_dt(val: Any) -> Optional[datetime]:
        if isinstance(val, datetime):
            return val.replace(tzinfo=timezone.utc) if val.tzinfo is None else val
        if isinstance(val, str):
            try:
                dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
                return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
            except ValueError:
                return None
        return None

    # Date bounds + previous period bounds
    prev_start: Optional[datetime] = None
    prev_end: Optional[datetime] = None
    comp_label = "overall"
    start: Optional[datetime] = None
    end: Optional[datetime] = None

    if norm_range == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = now.replace(hour=23, minute=59, second=59, microsecond=999000)
        prev_start = start - timedelta(days=1)
        prev_end = start - timedelta(microseconds=1)
        comp_label = "from yesterday"
    elif norm_range == "this week":
        start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        end = now.replace(hour=23, minute=59, second=59, microsecond=999000)
        prev_start = start - timedelta(days=7)
        prev_end = start - timedelta(microseconds=1)
        comp_label = "from last week"
    elif norm_range == "this month":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = now.replace(hour=23, minute=59, second=59, microsecond=999000)
        prev_end = start - timedelta(microseconds=1)
        prev_start = prev_end.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        comp_label = "from last month"
    elif norm_range == "this year":
        start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        end = now.replace(month=12, day=31, hour=23, minute=59, second=59, microsecond=999000)
        prev_start = start.replace(year=start.year - 1)
        prev_end = start - timedelta(microseconds=1)
        comp_label = "from last year"
    elif norm_range == "custom":
        start = datetime.fromisoformat(f"{startDate}T00:00:00+00:00") if startDate else datetime(1970, 1, 1, tzinfo=timezone.utc)
        end = datetime.fromisoformat(f"{endDate}T23:59:59+00:00") if endDate else now.replace(hour=23, minute=59, second=59, microsecond=999000)
        comp_label = "in selected range"

    raw_txs = await db["payment_transactions"].find({}).sort("created_at", -1).to_list(length=2000)
    mapped_txs: List[Dict[str, Any]] = []
    for idx, t in enumerate(raw_txs):
        dt = _parse_dt(t.get("created_at") or t.get("date")) or now
        raw_status = str(t.get("status") or "paid").lower()
        if raw_status in ("paid", "success", "captured", "completed"):
            tx_status = "paid"
        elif raw_status in ("initiated", "created", "pending"):
            tx_status = "pending"
        elif raw_status in ("failed", "failure", "error"):
            tx_status = "failed"
        elif raw_status in ("refunded", "refund"):
            tx_status = "refunded"
        else:
            tx_status = "paid"
        amt = int(t.get("amount") or 0)
        mapped_txs.append(
            {
                "id": str(t.get("transaction_id") or t.get("id") or t.get("_id") or f"tx-{idx}"),
                "invoiceNumber": t.get("invoice_number") or t.get("order_id") or f"INV-2026-{idx + 1:04d}",
                "userName": t.get("user_name") or t.get("business_name") or "Active Merchant",
                "userEmail": t.get("user_email") or t.get("email") or "billing@dhandagrow.com",
                "planName": t.get("plan") or t.get("plan_name") or "Pro",
                "amount": amt,
                "tax": int(t.get("gst_amount") or t.get("tax") or t.get("gst") or round(amt * 0.18)),
                "status": tx_status,
                "paymentMethod": t.get("payment_method") or "Cashfree",
                "date": dt.isoformat(),
                "_dt": dt,
            }
        )

    filtered_txs = (
        [t for t in mapped_txs if start <= t["_dt"] <= end]  # type: ignore[operator]
        if start and end
        else mapped_txs
    )
    prev_txs = (
        [t for t in mapped_txs if prev_start <= t["_dt"] <= prev_end]  # type: ignore[operator]
        if prev_start and prev_end
        else []
    )

    paid = [t for t in filtered_txs if t["status"] == "paid"]
    total_rev = sum(t["amount"] for t in paid)
    succ_cnt = len(paid)
    fail_cnt = sum(1 for t in filtered_txs if t["status"] == "failed")
    pend_cnt = sum(1 for t in filtered_txs if t["status"] == "pending")
    total_cnt = len(filtered_txs)
    succ_rate = round((succ_cnt / total_cnt) * 100, 1) if total_cnt > 0 else 0.0

    prev_paid = [t for t in prev_txs if t["status"] == "paid"]
    prev_rev = sum(t["amount"] for t in prev_paid)
    prev_succ = len(prev_paid)
    prev_fail = sum(1 for t in prev_txs if t["status"] == "failed")
    prev_pend = sum(1 for t in prev_txs if t["status"] == "pending")

    def _pct(cur: int, prv: int) -> Dict[str, Any]:
        if prv == 0:
            return {"text": "0%" if cur == 0 else "+100%", "pos": True}
        pct = round(((cur - prv) / prv) * 100, 1)
        return {"text": f"{'+' if pct >= 0 else ''}{pct}%", "pos": pct >= 0}

    has_comp = prev_start is not None and prev_end is not None
    rev_d = _pct(total_rev, prev_rev) if has_comp else None
    suc_d = _pct(succ_cnt, prev_succ) if has_comp else None
    fal_d = _pct(fail_cnt, prev_fail) if has_comp else None
    pen_d = _pct(pend_cnt, prev_pend) if has_comp else None

    # Revenue Datasets (Weekly: last 6 weeks, Monthly: last 6 months, Yearly: last 6 years)
    paid_all = [t for t in mapped_txs if t["status"] == "paid"]

    weekly_buckets = []
    for i in range(5, -1, -1):
        w_end = now - timedelta(days=i * 7)
        w_start = w_end - timedelta(days=7)
        val = sum(t["amount"] for t in paid_all if w_start < t["_dt"] <= w_end)
        weekly_buckets.append({"label": f"W{6 - i}", "value": val, "displayValue": f"₹{val:,}"})

    monthly_buckets = []
    for i in range(5, -1, -1):
        m_idx = (now.month - 1 - i) % 12 + 1
        y_val = now.year + ((now.month - 1 - i) // 12)
        m_start = datetime(y_val, m_idx, 1, tzinfo=timezone.utc)
        m_end = datetime(y_val + (1 if m_idx == 12 else 0), 1 if m_idx == 12 else m_idx + 1, 1, tzinfo=timezone.utc)
        val = sum(t["amount"] for t in paid_all if m_start <= t["_dt"] < m_end)
        monthly_buckets.append({"label": m_start.strftime("%b"), "value": val, "displayValue": f"₹{val:,}"})

    yearly_buckets = []
    for yr in range(now.year - 5, now.year + 1):
        y_start = datetime(yr, 1, 1, tzinfo=timezone.utc)
        y_end = datetime(yr + 1, 1, 1, tzinfo=timezone.utc)
        val = sum(t["amount"] for t in paid_all if y_start <= t["_dt"] < y_end)
        yearly_buckets.append({"label": str(yr), "value": val, "displayValue": f"₹{val:,}"})

    revenue_datasets = {
        "Weekly": _build_revenue_dataset(weekly_buckets),
        "Monthly": _build_revenue_dataset(monthly_buckets),
        "Yearly": _build_revenue_dataset(yearly_buckets),
    }

    # Plan Distribution & Plans from MongoDB users + billing_plans
    users = await db["users"].find({}, {"plan": 1, "subscription_plan": 1}).to_list(length=2000)
    plan_counts: Dict[str, int] = {}
    for u in users:
        p = str(u.get("plan") or u.get("subscription_plan") or "Free").strip() or "Free"
        plan_counts[p] = plan_counts.get(p, 0) + 1

    total_users = max(1, len(users))
    palette = ["#9333ea", "#06b6d4", "#f97316", "#10b981"]
    sorted_plans = sorted(plan_counts.items(), key=lambda x: x[1], reverse=True)[:3]
    plan_distribution = [
        {
            "name": name,
            "count": cnt,
            "percentage": round((cnt / total_users) * 100),
            "color": palette[idx % len(palette)],
        }
        for idx, (name, cnt) in enumerate(sorted_plans)
    ]

    plans_docs = await db["billing_plans"].find({}).to_list(length=20)
    if not plans_docs:
        await db["billing_plans"].insert_many([{**p} for p in DEFAULT_BILLING_PLANS])
        plans_docs = await db["billing_plans"].find({}).to_list(length=20)

    plans_out = []
    for p in plans_docs:
        p.pop("_id", None)
        p_name = str(p.get("name") or "")
        p["activeSubscribers"] = plan_counts.get(p_name, 0)
        plans_out.append(p)

    for t in filtered_txs:
        t.pop("_dt", None)

    return {
        "plans": plans_out,
        "transactions": filtered_txs,
        "backendConnected": True,
        "range": range_param,
        "revenueDatasets": revenue_datasets,
        "planDistribution": {
            "totalUsers": len(users),
            "items": plan_distribution,
        },
        "metrics": {
            "monthlyRecurringRevenue": total_rev,
            "totalRevenue": total_rev,
            "totalTax": sum(t["tax"] for t in paid),
            "successfulPayments": succ_cnt,
            "failedPayments": fail_cnt,
            "pendingPayments": pend_cnt,
            "totalTransactions": total_cnt,
            "successRate": succ_rate,
            "comparisonLabel": comp_label,
            "revenueChangePct": rev_d["text"] if rev_d else None,
            "revenuePositive": rev_d["pos"] if rev_d else True,
            "successChangePct": suc_d["text"] if suc_d else None,
            "successPositive": suc_d["pos"] if suc_d else True,
            "failedChangePct": fal_d["text"] if fal_d else None,
            "failedPositive": fal_d["pos"] if fal_d else False,
            "pendingChangePct": pen_d["text"] if pen_d else None,
            "pendingPositive": pen_d["pos"] if pen_d else True,
        },
    }


@router.patch("/billing")
async def admin_update_billing_plan(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    plan_id = str(body.get("id") or "").strip()
    if not plan_id:
        raise HTTPException(status_code=400, detail="Plan ID is required")

    update_fields: Dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
    if body.get("price") is not None:
        update_fields["price"] = int(body["price"])
    if body.get("description") is not None:
        update_fields["description"] = str(body["description"])
    if body.get("features") is not None:
        update_fields["features"] = body["features"]

    await db["billing_plans"].update_one({"id": plan_id}, {"$set": update_fields})
    updated = await db["billing_plans"].find_one({"id": plan_id})
    if not updated:
        raise HTTPException(status_code=404, detail="Plan not found")
    updated.pop("_id", None)

    await _create_admin_notification(
        db,
        title=f"Pricing Plan Updated: {updated.get('name', plan_id)}",
        message=f"Plan price updated to ₹{updated.get('price', 0)}.",
        notif_type="info",
        category="Billing",
        action_url="/dashboard/billing",
    )
    return {"success": True, "plan": updated}


@router.get("/billing/transactions")
async def admin_get_billing_transactions(
    status: Optional[str] = Query(None),
    method: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    page: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1, le=200),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    now = datetime.now(timezone.utc)
    has_filters = bool((status and status != "All") or (method and method != "All") or (search and search.strip()))
    user_proj = {"email": 1, "name": 1, "full_name": 1, "business_name": 1, "plan": 1, "subscription_plan": 1, "avatar": 1}

    if (page is not None or limit is not None) and not has_filters:
        p = page or 1
        lim = limit or 10
        total = _get_admin_cache("billing_txs_total")
        if total is None:
            total = _set_admin_cache("billing_txs_total", await db["payment_transactions"].count_documents({}))
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        raw_txs = await db["payment_transactions"].find({}).sort("created_at", -1).skip(start).limit(lim).to_list(length=lim)
        users_by_id, users_by_email = await _fetch_users_by_ids(
            db,
            [str(t.get("user_id") or "") for t in raw_txs],
            user_proj,
            [str(t.get("user_email") or t.get("email") or "") for t in raw_txs],
        )
    else:
        raw_txs = await db["payment_transactions"].find({}).sort("created_at", -1).to_list(length=2000)
        users_docs = await db["users"].find({}, user_proj).to_list(length=5000)
        users_by_id = {str(u.get("_id")): u for u in users_docs if u.get("_id")}
        users_by_email = {str(u.get("email")).lower(): u for u in users_docs if u.get("email")}

    def _norm_status(val: Any) -> str:
        s = str(val or "SUCCESS").strip().upper()
        if s in ("PAID", "SUCCESS", "CAPTURED", "COMPLETED"):
            return "SUCCESS"
        if s in ("FAILED", "FAILURE", "ERROR"):
            return "FAILED"
        if s in ("REFUNDED", "REFUND"):
            return "REFUNDED"
        if s in ("PENDING", "CREATED", "INITIATED"):
            return "PENDING"
        return "SUCCESS"

    def _norm_method(val: Any) -> str:
        m = str(val or "UPI").strip().lower()
        if "autopay" in m or "mandate" in m:
            return "AutoPay Debit"
        if "card" in m or "credit" in m or "debit" in m:
            return "Card"
        if "net" in m or "bank" in m:
            return "Netbanking"
        return "UPI"

    def _tier_from_plan(plan_val: str) -> str:
        p = plan_val.lower()
        if "business" in p or "enterprise" in p:
            return "Enterprise"
        if "pro" in p or "growth" in p:
            return "Growth"
        return "Starter"

    items: List[Dict[str, Any]] = []
    for idx, t in enumerate(raw_txs):
        dt_raw = t.get("created_at") or t.get("date")
        if isinstance(dt_raw, datetime):
            dt = dt_raw.replace(tzinfo=timezone.utc) if dt_raw.tzinfo is None else dt_raw
        elif isinstance(dt_raw, str):
            try:
                parsed = datetime.fromisoformat(dt_raw.replace("Z", "+00:00"))
                dt = parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
            except ValueError:
                dt = now
        else:
            dt = now

        uid = str(t.get("user_id") or "")
        u_email = str(t.get("user_email") or t.get("email") or "").strip()
        user_doc = users_by_id.get(uid) or users_by_email.get(u_email.lower()) or {}

        merchant_name = str(t.get("user_name") or t.get("merchant_name") or user_doc.get("full_name") or user_doc.get("name") or "Active Merchant")
        merchant_email = u_email or str(user_doc.get("email") or "billing@dhandagrow.com")
        business_name = str(t.get("business_name") or user_doc.get("business_name") or f"{merchant_name} Enterprise")
        plan_or_item = str(t.get("plan") or t.get("plan_name") or t.get("description") or user_doc.get("plan") or "Pro Plan")
        amount = float(t.get("amount") or 0)
        gateway_fee = round(float(t.get("gateway_fee") if t.get("gateway_fee") is not None else amount * 0.018), 2)
        net_payout = round(float(t.get("net_payout") if t.get("net_payout") is not None else max(0.0, amount - gateway_fee)), 2)

        tx_status = _norm_status(t.get("status"))
        tx_method = _norm_method(t.get("payment_method"))
        order_id = str(t.get("order_id") or t.get("orderId") or f"ORD-DG-{dt.year}-{idx + 1:04d}")
        cf_payment_id = str(t.get("cf_payment_id") or t.get("payment_id") or t.get("razorpay_payment_id") or t.get("transaction_id") or f"cf_pay_{str(t.get('_id', idx))[-8:]}")

        raw_avatar = str(user_doc.get("avatar") or "")
        safe_avatar = (
            raw_avatar
            if raw_avatar and not (raw_avatar.startswith("data:image/") and len(raw_avatar) > 16000)
            else f"https://ui-avatars.com/api/?name={merchant_name.replace(' ', '+')}&background=7d36fa&color=fff"
        )

        row = {
            "id": str(t.get("id") or t.get("_id") or f"TXN-{idx + 1}"),
            "orderId": order_id,
            "cfPaymentId": cf_payment_id,
            "timestamp": dt.strftime("%d %b %Y, %I:%M %p"),
            "merchantName": merchant_name,
            "merchantEmail": merchant_email,
            "businessName": business_name,
            "businessTier": _tier_from_plan(plan_or_item),
            "avatar": safe_avatar,
            "planOrItem": plan_or_item,
            "amount": amount,
            "gatewayFee": gateway_fee,
            "netPayout": net_payout,
            "paymentMethod": tx_method,
            "methodDetail": str(t.get("method_detail") or t.get("payment_method") or f"{tx_method} Gateway"),
            "status": tx_status,
            "bankRefNumber": t.get("bank_ref_number") or t.get("utr") or t.get("rrn"),
            "invoiceNumber": str(t.get("invoice_number") or f"INV-{dt.year}-{idx + 1:04d}"),
        }

        if status and status != "All" and row["status"] != status:
            continue
        if method and method != "All" and row["paymentMethod"] != method:
            continue
        if search and search.strip():
            q = search.strip().lower()
            if not (
                q in row["orderId"].lower()
                or q in row["cfPaymentId"].lower()
                or q in row["merchantName"].lower()
                or q in row["businessName"].lower()
                or q in row["planOrItem"].lower()
            ):
                continue

        items.append(row)

    total = len(items)
    if (page is not None or limit is not None) and not has_filters:
        p = page or 1
        lim = limit or 10
        cached_tot = _get_admin_cache("billing_txs_total") or total
        total_pages = max(1, (cached_tot + lim - 1) // lim)
        safe_p = min(p, total_pages)
        return {
            "transactions": items,
            "total": cached_tot,
            "page": safe_p,
            "limit": lim,
            "totalPages": total_pages,
        }
    if page is not None or limit is not None:
        p = page or 1
        lim = limit or 10
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        return {
            "transactions": items[start : start + lim],
            "total": total,
            "page": safe_p,
            "limit": lim,
            "totalPages": total_pages,
        }

    return {"transactions": items, "total": total}


@router.get("/billing/invoices")
async def admin_get_billing_invoices(
    page: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1, le=200),
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    now = datetime.now(timezone.utc)
    has_filters = bool((status and status != "All") or (search and search.strip()))
    user_proj = {"email": 1, "name": 1, "full_name": 1, "business_name": 1}

    if (page is not None or limit is not None) and not has_filters:
        p = page or 1
        lim = limit or 10
        total = _get_admin_cache("billing_invoices_total")
        if total is None:
            total = _set_admin_cache("billing_invoices_total", await db["invoices"].count_documents({}))
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        raw_invoices = await db["invoices"].find({}).sort("created_at", -1).skip(start).limit(lim).to_list(length=lim)
        users_by_id, _ = await _fetch_users_by_ids(
            db,
            [str(inv.get("user_id") or "") for inv in raw_invoices],
            user_proj,
        )
    else:
        raw_invoices = await db["invoices"].find({}).sort("created_at", -1).to_list(length=2000)
        users_docs = await db["users"].find({}, user_proj).to_list(length=5000)
        users_by_id = {str(u.get("_id")): u for u in users_docs if u.get("_id")}

    items: List[Dict[str, Any]] = []
    for idx, inv in enumerate(raw_invoices):
        dt_raw = inv.get("created_at")
        if isinstance(dt_raw, datetime):
            dt = dt_raw.replace(tzinfo=timezone.utc) if dt_raw.tzinfo is None else dt_raw
        elif isinstance(dt_raw, str):
            try:
                parsed = datetime.fromisoformat(dt_raw.replace("Z", "+00:00"))
                dt = parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
            except ValueError:
                dt = now
        else:
            dt = now

        uid = str(inv.get("user_id") or "")
        user_doc = users_by_id.get(uid) or {}
        merchant_name = str(
            inv.get("merchant_name")
            or inv.get("user_name")
            or user_doc.get("full_name")
            or user_doc.get("name")
            or "Active Merchant"
        )
        business_name = str(
            inv.get("business_name")
            or user_doc.get("business_name")
            or f"{merchant_name} Enterprise"
        )
        taxable = round(float(inv.get("base_amount") or 0), 2)
        gst = round(float(inv.get("gst_amount") or 0), 2)
        total = round(float(inv.get("total_amount") or (taxable + gst)), 2)
        cycle = str(inv.get("billing_cycle") or "").strip().capitalize()
        plan_name = str(inv.get("plan_name") or "Pro Plan")
        plan_label = f"{plan_name} ({cycle})" if cycle and cycle.lower() not in plan_name.lower() else plan_name
        raw_status = str(inv.get("status") or "PAID").strip().upper()
        inv_status = "REFUNDED" if raw_status in ("REFUNDED", "REFUND") else "PAID"

        items.append(
            {
                "id": str(inv.get("_id") or f"INV-{idx + 1}"),
                "invoiceNo": str(inv.get("invoice_number") or f"INV-{dt.year}-{idx + 1:04d}"),
                "merchantName": merchant_name,
                "businessName": business_name,
                "plan": plan_label,
                "taxableAmount": taxable,
                "gstAmount": gst,
                "totalAmount": total,
                "date": dt.strftime("%d %b %Y"),
                "status": inv_status,
            }
        )

    summary = {
        "totalTaxable": round(sum(x["taxableAmount"] for x in items), 2),
        "totalGst": round(sum(x["gstAmount"] for x in items), 2),
        "totalBilled": round(sum(x["totalAmount"] for x in items), 2),
        "totalCount": len(items),
    }

    filtered = items
    if status and status != "All":
        filtered = [x for x in filtered if x["status"] == status]
    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            x for x in filtered
            if (
                q in x["invoiceNo"].lower()
                or q in x["merchantName"].lower()
                or q in x["businessName"].lower()
                or q in x["plan"].lower()
            )
        ]

    total = len(filtered)
    if (page is not None or limit is not None) and not has_filters:
        p = page or 1
        lim = limit or 10
        cached_tot = _get_admin_cache("billing_invoices_total") or total
        total_pages = max(1, (cached_tot + lim - 1) // lim)
        safe_p = min(p, total_pages)
        return {
            "invoices": filtered,
            "total": cached_tot,
            "page": safe_p,
            "limit": lim,
            "totalPages": total_pages,
            "summary": summary,
        }
    if page is not None or limit is not None:
        p = page or 1
        lim = limit or 10
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        paged_items = filtered[start : start + lim]
    else:
        safe_p = 1
        lim = total
        total_pages = 1
        paged_items = filtered

    return {
        "invoices": paged_items,
        "total": total,
        "page": safe_p,
        "limit": lim,
        "totalPages": total_pages,
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# 6. Admin Credits Management (GET / POST adjust / PATCH config)
# ---------------------------------------------------------------------------

DEFAULT_CREDIT_SERVICES: List[Dict[str, Any]] = [
    {"id": "SRV-1", "name": "AI Product Photography Studio", "category": "Image & Video", "provider": "Flux 1.1 Pro & ComfyUI", "model": "flux-dev-product-v2.1", "creditCost": 15, "costUnit": "Per High-Res Image Render", "isActive": True, "dailyUsageAvg": 12450, "iconType": "camera"},
    {"id": "SRV-2", "name": "AI Avatar Studio Photoshoot", "category": "Image & Video", "provider": "Midjourney API / SDXL", "model": "indian-avatar-realism-v4", "creditCost": 25, "costUnit": "Per 4 Model Poses", "isActive": True, "dailyUsageAvg": 8200, "iconType": "wand"},
    {"id": "SRV-3", "name": "AI Website Builder (Full Store)", "category": "Document & Search", "provider": "OpenAI & Claude 3.7", "model": "claude-3.7-sonnet-webgen", "creditCost": 100, "costUnit": "Per Multi-page Generation", "isActive": True, "dailyUsageAvg": 3100, "iconType": "doc"},
    {"id": "SRV-4", "name": "Viral Reel & Video Script AI", "category": "Image & Video", "provider": "Runway Gen-3 & Sora", "model": "runway-gen3-alpha-turbo", "creditCost": 45, "costUnit": "Per 15s HD Video", "isActive": True, "dailyUsageAvg": 4800, "iconType": "camera"},
    {"id": "SRV-5", "name": "WhatsApp AI Sales Agent", "category": "Conversational", "provider": "Llama 3.3 70B Groq", "model": "llama-3.3-70b-versatile", "creditCost": 1, "costUnit": "Per 5 Replies", "isActive": True, "dailyUsageAvg": 29500, "iconType": "chat"},
    {"id": "SRV-6", "name": "SEO Blog & Product Copywriter", "category": "Text & Copy", "provider": "OpenAI GPT-4o", "model": "gpt-4o-mini-copy", "creditCost": 5, "costUnit": "Per 1,500 Word Article", "isActive": True, "dailyUsageAvg": 6700, "iconType": "doc"},
]

DEFAULT_CREDIT_PACKAGES: List[Dict[str, Any]] = [
    {"id": "PKG-1", "name": "Starter Mini Top-up", "credits": 500, "bonusCredits": 25, "priceINR": 299, "validityDays": 90, "isActive": True, "totalSold": 412},
    {"id": "PKG-2", "name": "Growth Power Pack", "credits": 2500, "bonusCredits": 250, "priceINR": 999, "validityDays": 180, "isActive": True, "popularBadge": "MOST POPULAR", "totalSold": 890},
    {"id": "PKG-3", "name": "Enterprise Bulk Pack", "credits": 10000, "bonusCredits": 1500, "priceINR": 3499, "validityDays": 365, "isActive": True, "popularBadge": "BEST VALUE", "totalSold": 234},
]

DEFAULT_CREDIT_REFUND_RULES: List[Dict[str, Any]] = [
    {"id": "RULE-1", "triggerEvent": "GPU Render Timeout (> 120s)", "description": "Automatically refund credits if image/video generation fails due to GPU node timeout.", "refundPercentage": 100, "bonusCompensation": 5, "autoApprove": True, "maxRetries": 2, "isActive": True},
    {"id": "RULE-2", "triggerEvent": "Upstream LLM API 5xx Error", "description": "Instant full credit rollback when OpenAI/Anthropic/Groq returns an internal server error.", "refundPercentage": 100, "bonusCompensation": 0, "autoApprove": True, "maxRetries": 3, "isActive": True},
    {"id": "RULE-3", "triggerEvent": "NSFW / Safety False Positive", "description": "Refund 50% credits for blocked renders flagged for manual admin review.", "refundPercentage": 50, "bonusCompensation": 0, "autoApprove": False, "maxRetries": 1, "isActive": False},
]


@router.get("/credits")
async def admin_get_credits(
    page: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1, le=200),
    search: Optional[str] = Query(None),
    tx_type: Optional[str] = Query(None),
    tier: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    now = datetime.now(timezone.utc)
    cached_credits = _get_admin_cache("credits_full")
    if cached_credits is not None:
        tx_items = cached_credits["tx_items"]
        ledger_stats = cached_credits["ledger_stats"]
        kpis = cached_credits["kpis"]
        chart_data_map = cached_credits["chart_data_map"]
        plan_dist_items = cached_credits["plan_dist_items"]
        total_users_cnt_raw = cached_credits["total_users_cnt"]
        services = cached_credits["services"]
        packages = cached_credits["packages"]
        refund_rules = cached_credits["refund_rules"]
        merchants = cached_credits["merchants"]
    else:
        raw_txs = await db["credit_transactions"].find({}).sort("created_at", -1).to_list(length=1000)
        users_docs = await db["users"].find(
            {}, {"email": 1, "name": 1, "full_name": 1, "business_name": 1, "plan": 1, "subscription_plan": 1, "credits": 1, "credit_balance": 1, "avatar": 1}
        ).to_list(length=5000)

        users_by_id = {str(u.get("_id")): u for u in users_docs if u.get("_id")}
        users_by_email = {str(u.get("email")).lower(): u for u in users_docs if u.get("email")}

        def _map_type(raw_type: Any, feature: Any, amount: int) -> str:
            t = str(raw_type or "").lower()
            if "manual_grant" in t or "grant" in t:
                return "Manual Grant"
            if "manual_deduct" in t or "deduct" in t and "usage" not in t and not feature:
                return "Manual Deduction"
            if "refund" in t:
                return "Failed Job Refund"
            if "expir" in t:
                return "Expired"
            if "purchase" in t or "topup" in t or "pack" in t:
                return "Pack Purchase"
            if "plan" in t or "allocation" in t:
                return "Plan Allocation"
            if amount < 0 or t == "deduction":
                return "AI Generation"
            return "Plan Allocation"

        def _tier(plan_val: Any) -> str:
            p = str(plan_val or "").lower()
            if "business" in p or "enterprise" in p:
                return "Enterprise"
            if "pro" in p:
                return "Pro"
            if "growth" in p:
                return "Growth"
            return "Starter"

        tx_items: List[Dict[str, Any]] = []
        total_issued = 0
        total_consumed = 0
        expired_reclaimed = 0

        for idx, t in enumerate(raw_txs):
            dt_raw = t.get("created_at")
            if isinstance(dt_raw, datetime):
                dt = dt_raw.replace(tzinfo=timezone.utc) if dt_raw.tzinfo is None else dt_raw
            elif isinstance(dt_raw, str):
                try:
                    parsed = datetime.fromisoformat(dt_raw.replace("Z", "+00:00"))
                    dt = parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
                except ValueError:
                    dt = now
            else:
                dt = now

            uid = str(t.get("user_id") or "")
            u_email = str(t.get("user_email") or t.get("email") or "").strip()
            user_doc = users_by_id.get(uid) or users_by_email.get(u_email.lower()) or {}

            merchant_name = str(t.get("merchant_name") or user_doc.get("full_name") or user_doc.get("name") or "Active Merchant")
            merchant_email = u_email or str(user_doc.get("email") or "merchant@dhandagrow.in")
            business_name = str(t.get("business_name") or user_doc.get("business_name") or f"{merchant_name} Enterprise")
            plan_name = str(user_doc.get("plan") or user_doc.get("subscription_plan") or "Starter")

            raw_amt = int(t.get("amount") or 0)
            tx_type_raw = str(t.get("transaction_type") or "").lower()
            is_deduction = raw_amt < 0 or tx_type_raw in ("deduction", "usage", "manual_deduction", "expired")
            signed_credits = -abs(raw_amt) if is_deduction else abs(raw_amt)

            if signed_credits > 0:
                total_issued += signed_credits
            else:
                if "expir" in tx_type_raw:
                    expired_reclaimed += abs(signed_credits)
                else:
                    total_consumed += abs(signed_credits)

            feature = t.get("feature") or t.get("service_name") or "AI Credit Activity"
            raw_avatar = str(user_doc.get("avatar") or "")
            safe_avatar = (
                raw_avatar
                if raw_avatar and not (raw_avatar.startswith("data:image/") and len(raw_avatar) > 16000)
                else f"https://ui-avatars.com/api/?name={merchant_name.replace(' ', '+')}&background=7d36fa&color=fff"
            )
            tx_items.append(
                {
                    "id": str(t.get("id") or t.get("_id") or f"CRD-{idx + 1}"),
                    "timestamp": dt.strftime("%d %b %Y, %I:%M %p"),
                    "_dt": dt,
                    "merchantName": merchant_name,
                    "merchantEmail": merchant_email,
                    "businessName": business_name,
                    "businessTier": _tier(plan_name),
                    "avatar": safe_avatar,
                    "type": _map_type(t.get("transaction_type"), t.get("feature"), signed_credits),
                    "serviceName": str(feature).replace("_", " ").title(),
                    "credits": signed_credits,
                    "balanceBefore": int(t.get("balance_before") or 0),
                    "balanceAfter": int(t.get("balance_after") or 0),
                    "adminActor": t.get("admin_actor"),
                    "reason": t.get("reason"),
                    "ticketRef": t.get("ticket_ref"),
                    "status": str(t.get("status") or "Completed"),
                    "amount": int(t.get("price_inr") or 0),
                }
            )

        available_circulation = sum(
            int(u.get("credits") if u.get("credits") is not None else (u.get("credit_balance") or 0))
            for u in users_docs
        )
        if available_circulation == 0 and total_issued > total_consumed:
            available_circulation = max(0, total_issued - total_consumed - expired_reclaimed)

        services = await db["credit_services"].find({}).to_list(length=50)
        if not services:
            await db["credit_services"].insert_many([{**s} for s in DEFAULT_CREDIT_SERVICES])
            services = await db["credit_services"].find({}).to_list(length=50)
        for s in services:
            s.pop("_id", None)

        packages = await db["credit_packages"].find({}).to_list(length=50)
        if not packages:
            await db["credit_packages"].insert_many([{**p} for p in DEFAULT_CREDIT_PACKAGES])
            packages = await db["credit_packages"].find({}).to_list(length=50)
        for p in packages:
            p.pop("_id", None)

        refund_rules = await db["credit_refund_rules"].find({}).to_list(length=50)
        if not refund_rules:
            await db["credit_refund_rules"].insert_many([{**r} for r in DEFAULT_CREDIT_REFUND_RULES])
            refund_rules = await db["credit_refund_rules"].find({}).to_list(length=50)
        for r in refund_rules:
            r.pop("_id", None)

        merchants = [
            {
                "email": str(u.get("email")),
                "name": str(u.get("full_name") or u.get("name") or u.get("email")),
                "businessName": str(u.get("business_name") or u.get("full_name") or u.get("name") or "Merchant"),
            }
            for u in users_docs[:100]
            if u.get("email")
        ]

        def _build_credit_buckets(days_span: int, count: int = 7, label_fmt: str = "%b %d") -> Dict[str, Any]:
            labels: List[str] = []
            issued_arr: List[int] = []
            consumed_arr: List[int] = []
            avail_arr: List[int] = []
            step_days = max(1, days_span // count)
            for i in range(count - 1, -1, -1):
                b_end = now - timedelta(days=i * step_days)
                b_start = b_end - timedelta(days=step_days)
                labels.append(b_end.strftime(label_fmt))
                iss = sum(t["credits"] for t in tx_items if t["credits"] > 0 and b_start < t["_dt"] <= b_end)
                con = sum(abs(t["credits"]) for t in tx_items if t["credits"] < 0 and b_start < t["_dt"] <= b_end)
                issued_arr.append(iss)
                consumed_arr.append(con)
                avail_arr.append(max(0, iss - con))
            return {"labels": labels, "issued": issued_arr, "consumed": consumed_arr, "available": avail_arr}

        chart_data_map = {
            "7D": _build_credit_buckets(7, 7, "%b %d"),
            "30D": _build_credit_buckets(30, 7, "%b %d"),
            "90D": _build_credit_buckets(90, 7, "%b %d"),
            "1Y": _build_credit_buckets(365, 7, "%b %y"),
        }

        plan_counts: Dict[str, int] = {}
        for u in users_docs:
            p = str(u.get("plan") or u.get("subscription_plan") or "Free").strip() or "Free"
            plan_counts[p] = plan_counts.get(p, 0) + 1
        total_users_cnt = max(1, len(users_docs))
        palette = ["#a855f7", "#06b6d4", "#f97316", "#10b981"]
        sorted_plans = sorted(plan_counts.items(), key=lambda x: x[1], reverse=True)[:3]
        plan_dist_items = [
            {
                "name": name,
                "count": cnt,
                "percentage": round((cnt / total_users_cnt) * 100),
                "color": palette[idx % len(palette)],
            }
            for idx, (name, cnt) in enumerate(sorted_plans)
        ]

        d30_start = now - timedelta(days=30)
        d60_start = now - timedelta(days=60)
        iss_30 = sum(t["credits"] for t in tx_items if t["credits"] > 0 and t["_dt"] >= d30_start)
        iss_prev = sum(t["credits"] for t in tx_items if t["credits"] > 0 and d60_start <= t["_dt"] < d30_start)
        con_30 = sum(abs(t["credits"]) for t in tx_items if t["credits"] < 0 and t["_dt"] >= d30_start)
        con_prev = sum(abs(t["credits"]) for t in tx_items if t["credits"] < 0 and d60_start <= t["_dt"] < d30_start)

        def _pct_lbl(cur: int, prv: int) -> str:
            if prv == 0:
                return "0% this month" if cur == 0 else "+100% this month"
            pct = round(((cur - prv) / prv) * 100, 1)
            return f"{'+' if pct >= 0 else ''}{pct}% this month"

        issued_trend = _pct_lbl(iss_30, iss_prev)
        consumed_trend = _pct_lbl(con_30, con_prev)
        circ_pct = round((available_circulation / max(1, total_issued)) * 100, 1)
        circulation_trend = f"{circ_pct}% of issued active"
        expired_pct = round((expired_reclaimed / max(1, total_issued)) * 100, 1)
        expired_trend = f"{expired_pct}% reclaimed rate"

        for t in tx_items:
            t.pop("_dt", None)

        ledger_stats = {
            "totalCount": len(tx_items),
            "totalAdded": sum(t["credits"] for t in tx_items if t["credits"] > 0),
            "totalConsumed": sum(abs(t["credits"]) for t in tx_items if t["credits"] < 0),
            "totalRevenue": sum(t.get("amount") or 0 for t in tx_items),
        }
        kpis = {
            "totalIssued": total_issued,
            "totalConsumed": total_consumed,
            "availableCirculation": available_circulation,
            "expiredReclaimed": expired_reclaimed,
            "activeWallets": len(users_docs),
            "issuedTrend": issued_trend,
            "consumedTrend": consumed_trend,
            "circulationTrend": circulation_trend,
            "expiredTrend": expired_trend,
        }
        total_users_cnt_raw = len(users_docs)
        _set_admin_cache("credits_full", {
            "tx_items": tx_items,
            "ledger_stats": ledger_stats,
            "kpis": kpis,
            "chart_data_map": chart_data_map,
            "plan_dist_items": plan_dist_items,
            "total_users_cnt": total_users_cnt_raw,
            "services": services,
            "packages": packages,
            "refund_rules": refund_rules,
            "merchants": merchants,
        })

    filtered_txs = tx_items
    if tx_type and tx_type != "ALL":
        if tx_type == "CREDITS_IN":
            filtered_txs = [t for t in filtered_txs if t["credits"] > 0]
        elif tx_type == "CREDITS_OUT":
            filtered_txs = [t for t in filtered_txs if t["credits"] < 0]
        else:
            filtered_txs = [t for t in filtered_txs if t["type"] == tx_type]
    if tier and tier != "ALL":
        filtered_txs = [t for t in filtered_txs if t["businessTier"] == tier]
    if search and search.strip():
        q = search.strip().lower()
        filtered_txs = [
            t for t in filtered_txs
            if (
                q in t["id"].lower()
                or q in t["merchantName"].lower()
                or q in t["businessName"].lower()
                or q in t["merchantEmail"].lower()
                or q in str(t.get("serviceName") or "").lower()
            )
        ]

    total = len(filtered_txs)
    if page is not None or limit is not None:
        p = page or 1
        lim = limit or 10
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        paged_txs = filtered_txs[start : start + lim]
    else:
        safe_p = 1
        lim = total
        total_pages = 1
        paged_txs = filtered_txs

    return {
        "transactions": paged_txs,
        "total": total,
        "page": safe_p,
        "limit": lim,
        "totalPages": total_pages,
        "ledgerStats": ledger_stats,
        "kpis": kpis,
        "chartDataMap": chart_data_map,
        "planDistribution": {
            "totalUsers": total_users_cnt_raw,
            "items": plan_dist_items,
        },
        "services": services,
        "packages": packages,
        "refundRules": refund_rules,
        "merchants": merchants,
    }


@router.post("/credits/adjust")
async def admin_adjust_credits(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    amount = int(body.get("amount") or 0)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be greater than 0")

    action = str(body.get("action") or "Grant")
    is_grant = action.lower() == "grant"
    delta = amount if is_grant else -amount
    email = str(body.get("merchantEmail") or "").strip().lower()
    merchant_name = str(body.get("merchantName") or "Merchant").strip()
    business_name = str(body.get("businessName") or merchant_name).strip()
    reason_type = str(body.get("reasonType") or "Admin Adjustment").strip()
    description = str(body.get("description") or f"{reason_type} applied by admin.").strip()
    ticket_ref = body.get("ticketRef")

    user_doc = await db["users"].find_one({"email": email}) if email else None
    bal_before = int((user_doc or {}).get("credits") if (user_doc or {}).get("credits") is not None else ((user_doc or {}).get("credit_balance") or 0))
    bal_after = max(0, bal_before + delta)

    if user_doc:
        await db["users"].update_one(
            {"_id": user_doc["_id"]},
            {"$set": {"credits": bal_after, "credit_balance": bal_after, "updated_at": datetime.now(timezone.utc)}},
        )

    now = datetime.now(timezone.utc)
    tx_id = f"TXN-CR-{uuid4().hex[:6].upper()}"
    doc = {
        "id": tx_id,
        "user_id": str(user_doc["_id"]) if user_doc else "",
        "user_email": email,
        "merchant_name": (user_doc or {}).get("full_name") or (user_doc or {}).get("name") or merchant_name,
        "business_name": (user_doc or {}).get("business_name") or business_name,
        "transaction_type": "manual_grant" if is_grant else "manual_deduction",
        "amount": amount,
        "feature": f"Manual Admin Adjustment: {reason_type}",
        "balance_before": bal_before,
        "balance_after": bal_after,
        "admin_actor": current_user.email or "Super Admin",
        "reason": description,
        "ticket_ref": ticket_ref,
        "status": "Completed",
        "created_at": now,
    }
    await db["credit_transactions"].insert_one(doc)
    await _create_admin_notification(
        db,
        title=f"Credits {'Granted' if is_grant else 'Deducted'}: {amount:,}",
        message=f"{amount:,} credits {'granted to' if is_grant else 'deducted from'} {doc['business_name']}.",
        notif_type="info",
        category="Credits",
        action_url="/dashboard/credits",
    )

    return {
        "success": True,
        "transaction": {
            "id": tx_id,
            "timestamp": now.strftime("%d %b %Y, %I:%M %p"),
            "merchantName": doc["merchant_name"],
            "merchantEmail": email or "merchant@dhandagrow.in",
            "businessName": doc["business_name"],
            "businessTier": "Growth",
            "avatar": f"https://ui-avatars.com/api/?name={doc['merchant_name'].replace(' ', '+')}&background=7d36fa&color=fff",
            "type": "Manual Grant" if is_grant else "Manual Deduction",
            "serviceName": doc["feature"],
            "credits": delta,
            "balanceBefore": bal_before,
            "balanceAfter": bal_after,
            "adminActor": doc["admin_actor"],
            "reason": description,
            "ticketRef": ticket_ref,
            "status": "Completed",
        },
    }


@router.patch("/credits/config")
async def admin_update_credits_config(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    kind = str(body.get("kind") or "").strip()

    if kind == "service_update":
        srv = body.get("service") or {}
        srv_id = str(srv.get("id") or "").strip()
        if not srv_id:
            raise HTTPException(status_code=400, detail="Service ID is required")
        await db["credit_services"].update_one(
            {"id": srv_id},
            {"$set": {"creditCost": int(srv.get("creditCost") or 1), "costUnit": str(srv.get("costUnit") or ""), "isActive": bool(srv.get("isActive", True))}},
        )
        return {"success": True}

    if kind == "service_toggle":
        srv_id = str(body.get("id") or "").strip()
        is_active = bool(body.get("isActive", True))
        await db["credit_services"].update_one({"id": srv_id}, {"$set": {"isActive": is_active}})
        return {"success": True}

    if kind == "rule_toggle":
        rule_id = str(body.get("id") or "").strip()
        is_active = bool(body.get("isActive", True))
        await db["credit_refund_rules"].update_one({"id": rule_id}, {"$set": {"isActive": is_active}})
        return {"success": True}

    if kind == "package_create":
        pkg = body.get("package") or {}
        pkg_id = str(pkg.get("id") or f"PKG-{uuid4().hex[:5].upper()}")
        doc = {
            "id": pkg_id,
            "name": str(pkg.get("name") or "New Pack").strip(),
            "credits": int(pkg.get("credits") or 0),
            "bonusCredits": int(pkg.get("bonusCredits") or 0),
            "priceINR": int(pkg.get("priceINR") or 0),
            "validityDays": int(pkg.get("validityDays") or 90),
            "isActive": bool(pkg.get("isActive", True)),
            "totalSold": 0,
        }
        await db["credit_packages"].insert_one({**doc})
        return {"success": True, "package": doc}

    raise HTTPException(status_code=400, detail="Unsupported config kind")


# ---------------------------------------------------------------------------
# 7. Admin AI Engine & Tool Infrastructure (GET / PATCH)
# ---------------------------------------------------------------------------

DEFAULT_AI_TOOLS: List[Dict[str, Any]] = [
    {"id": "tool-1", "toolName": "Hinglish AI Copywriter & Caption Pro", "category": "Text", "featureKey": "copywriter", "requestsToday": 0, "tokensUsed": 0, "latencyMs": 320, "status": "operational"},
    {"id": "tool-2", "toolName": "WhatsApp Automated Sales & Chat Bot", "category": "Automation", "featureKey": "whatsapp", "requestsToday": 0, "tokensUsed": 0, "latencyMs": 240, "status": "operational"},
    {"id": "tool-3", "toolName": "AI Product Photoshoot & Avatar Studio", "category": "Social", "featureKey": "photoshoot", "requestsToday": 0, "tokensUsed": 0, "latencyMs": 580, "status": "operational"},
    {"id": "tool-4", "toolName": "AI Website & Storefront Builder", "category": "Automation", "featureKey": "website_builder", "requestsToday": 0, "tokensUsed": 0, "latencyMs": 640, "status": "operational"},
    {"id": "tool-5", "toolName": "Viral Reel & Video Script Generator", "category": "Video", "featureKey": "video", "requestsToday": 0, "tokensUsed": 0, "latencyMs": 490, "status": "operational"},
    {"id": "tool-6", "toolName": "SEO Blog & Brand Kit Intelligence", "category": "Text", "featureKey": "brand_kit", "requestsToday": 0, "tokensUsed": 0, "latencyMs": 290, "status": "operational"},
]


@router.get("/ai-tools")
async def admin_get_ai_tools(
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    from app.core.config import settings

    db = get_database()
    tools = await db["ai_tools"].find({}).to_list(length=50)
    if not tools:
        await db["ai_tools"].insert_many([{**t} for t in DEFAULT_AI_TOOLS])
        tools = await db["ai_tools"].find({}).to_list(length=50)

    # Aggregate real usage from credit_transactions by feature
    raw_txs = await db["credit_transactions"].find(
        {}, {"feature": 1, "amount": 1}
    ).to_list(length=3000)

    feature_counts: Dict[str, int] = {}
    feature_credits: Dict[str, int] = {}
    for tx in raw_txs:
        feat = str(tx.get("feature") or "").lower()
        amt = abs(int(tx.get("amount") or 0))
        if not feat:
            continue
        feature_counts[feat] = feature_counts.get(feat, 0) + 1
        feature_credits[feat] = feature_credits.get(feat, 0) + amt

    tools_out: List[Dict[str, Any]] = []
    for t in tools:
        t.pop("_id", None)
        fkey = str(t.get("featureKey") or "").lower()
        matched_reqs = 0
        matched_creds = 0
        for feat_name, cnt in feature_counts.items():
            if fkey and fkey in feat_name:
                matched_reqs += cnt
                matched_creds += feature_credits.get(feat_name, 0)

        req_count = matched_reqs if matched_reqs > 0 else int(t.get("requestsToday") or 0)
        tokens_est = (matched_creds * 450) if matched_creds > 0 else int(t.get("tokensUsed") or 0)
        tools_out.append(
            {
                "id": str(t.get("id")),
                "toolName": str(t.get("toolName")),
                "category": str(t.get("category") or "Text"),
                "requestsToday": req_count,
                "tokensUsed": tokens_est,
                "latencyMs": int(t.get("latencyMs") or 300),
                "status": str(t.get("status") or "operational"),
            }
        )

    total_tokens = sum(x["tokensUsed"] for x in tools_out)
    total_reqs = sum(x["requestsToday"] for x in tools_out)
    active_count = sum(1 for x in tools_out if x["status"] == "operational")
    avg_latency = round(sum(x["latencyMs"] for x in tools_out) / max(1, len(tools_out)))

    return {
        "aiTools": tools_out,
        "backendConnected": True,
        "backendAiConfig": {
            "provider": "openai",
            "text_model": getattr(settings, "OPENAI_TEXT_MODEL", "gpt-4.1-mini"),
            "image_model": getattr(settings, "OPENAI_IMAGE_MODEL", "gpt-image-1-mini"),
            "reasoning_model": getattr(settings, "OPENAI_REASONING_MODEL", "gpt-4.1-mini"),
        },
        "summary": {
            "totalTokens": total_tokens,
            "totalRequestsToday": total_reqs,
            "activeModelsCount": active_count,
            "averageLatencyMs": avg_latency,
            "status": "SU AI Backend Online & Operational",
        },
    }


@router.patch("/ai-tools")
async def admin_update_ai_tool(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    tool_id = str(body.get("id") or "").strip()
    next_status = str(body.get("status") or "").strip()
    if not tool_id or next_status not in ("operational", "degraded", "maintenance"):
        raise HTTPException(status_code=400, detail="Valid tool ID and status required")

    await db["ai_tools"].update_one({"id": tool_id}, {"$set": {"status": next_status}})
    updated = await db["ai_tools"].find_one({"id": tool_id})
    if not updated:
        raise HTTPException(status_code=404, detail="AI Tool not found")
    updated.pop("_id", None)

    await _create_admin_notification(
        db,
        title=f"AI Tool Status: {updated.get('toolName', tool_id)}",
        message=f"Node status changed to {next_status}.",
        notif_type="info" if next_status == "operational" else "warning",
        category="AI Engine",
        action_url="/dashboard/ai-engine",
    )
    return {"success": True, "tool": updated}


# ---------------------------------------------------------------------------
# 8. Admin AI Photoshoot & Model Management (GET / PATCH / DELETE)
# ---------------------------------------------------------------------------

DEFAULT_AVATAR_MODELS: List[Dict[str, Any]] = [
    {"id": "priya_mumbai", "name": "Priya (Mumbai)", "gender": "Female", "age": "24-28 yrs", "style": "Contemporary Fashion & Sarees", "avatarImg": "https://images.unsplash.com/photo-1617627143750-d86bc21e42bb?w=400&auto=format&fit=crop&q=80", "tags": ["Silk Sarees", "Indo-Western", "Elegance"]},
    {"id": "ananya_delhi", "name": "Ananya (Jaipur)", "gender": "Female", "age": "22-26 yrs", "style": "Festive & Bridal Kundan", "avatarImg": "https://images.unsplash.com/photo-1534528741775-53994a69daeb?w=400&auto=format&fit=crop&q=80", "tags": ["Bridal", "Temple Jewelry", "Traditional"]},
    {"id": "kabir_bangalore", "name": "Kabir (Bangalore)", "gender": "Male", "age": "26-30 yrs", "style": "Executive & Designer Kurtas", "avatarImg": "https://images.unsplash.com/photo-1507003211169-0a1dd7228f2d?w=400&auto=format&fit=crop&q=80", "tags": ["Formal Suits", "Nehru Jackets", "Modern"]},
    {"id": "rohan_pune", "name": "Rohan (Pune)", "gender": "Male", "age": "21-25 yrs", "style": "Streetwear & Casuals", "avatarImg": "https://images.unsplash.com/photo-1500648767791-00dcc994a43e?w=400&auto=format&fit=crop&q=80", "tags": ["Sneakers", "Streetwear", "Athleisure"]},
    {"id": "meera_kolkata", "name": "Meera (Kolkata)", "gender": "Female", "age": "25-29 yrs", "style": "Handloom & Ethnic Wear", "avatarImg": "https://images.unsplash.com/photo-1544005313-94ddf0286df2?w=400&auto=format&fit=crop&q=80", "tags": ["Handloom", "Cotton", "Boutique"]},
]


@router.get("/photoshoot")
async def admin_get_photoshoot(
    request: Request,
    page: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1, le=200),
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    photoshoot_type: Optional[str] = Query(None),
    business: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    now = datetime.now(timezone.utc)
    base_url = str(request.base_url).rstrip("/")

    cached_ps = _get_admin_cache("photoshoot_full")
    if cached_ps is not None:
        models = cached_ps["models"]
        items = cached_ps["items"]
        all_businesses = cached_ps["businesses"]
        stats = cached_ps["stats"]
    else:
        models = await db["ai_avatar_models"]    .find({}).to_list(length=50)
        if not models:
            await db["ai_avatar_models"].insert_many([{**m} for m in DEFAULT_AVATAR_MODELS])
            models = await db["ai_avatar_models"].find({}).to_list(length=50)
        models_by_id: Dict[str, Dict[str, Any]] = {}
        for m in models:
            m.pop("_id", None)
            models_by_id[str(m.get("id"))] = m

        sessions = await db["photoshoot_sessions"].find({}).sort("created_at", -1).to_list(length=200)
        studio_images = await db["photoshoot_images"].find(
            {"image_type": {"$in": ["virtual_tryon", "ai_avatar"]}}
        ).sort("created_at", -1).to_list(length=300)
        users_docs = await db["users"].find(
            {}, {"email": 1, "name": 1, "full_name": 1, "business_name": 1, "avatar": 1}
        ).to_list(length=5000)
        users_by_id = {str(u.get("_id")): u for u in users_docs if u.get("_id")}

        def _abs_url(raw: Any, fallback: str) -> str:
            u = str(raw or "").strip()
            if not u:
                return fallback
            if u.startswith("data:image/") and len(u) > 16000:
                return fallback
            if "ngrok" in u and "/uploads/" in u:
                u = "/uploads/" + u.split("/uploads/", 1)[1]
            if u.startswith("http://") or u.startswith("https://") or u.startswith("data:"):
                return u
            return f"{base_url}{u if u.startswith('/') else '/' + u}"

        def _parse_dt(dt_raw: Any) -> datetime:
            if isinstance(dt_raw, datetime):
                return dt_raw.replace(tzinfo=timezone.utc) if dt_raw.tzinfo is None else dt_raw
            if isinstance(dt_raw, str):
                try:
                    parsed = datetime.fromisoformat(dt_raw.replace("Z", "+00:00"))
                    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
                except ValueError:
                    return now
            return now

        def _map_status(raw: Any) -> str:
            s = str(raw or "").lower()
            if s in ("completed", "done", "success", "ready"):
                return "Completed"
            if s in ("processing", "generating", "running"):
                return "Processing"
            return "Pending Review"

        merged_records: List[tuple[float, Dict[str, Any]]] = []
        seen_ids: set[str] = set()
        default_img = "https://images.unsplash.com/photo-1523275335684-37898b6baf30?w=400&auto=format&fit=crop&q=80"

        for img_doc in studio_images:
            dt = _parse_dt(img_doc.get("created_at"))
            rec_id = str(img_doc.get("image_id") or img_doc.get("_id") or "")
            if not rec_id or rec_id in seen_ids:
                continue
            seen_ids.add(rec_id)

            uid = str(img_doc.get("user_id") or "")
            user_doc = users_by_id.get(uid) or {}
            user_name = str(user_doc.get("full_name") or user_doc.get("name") or "Active User")
            business_name = str(user_doc.get("business_name") or f"{user_name} Studio")
            is_tryon = str(img_doc.get("image_type") or "") == "virtual_tryon"

            raw_out = img_doc.get("url") or img_doc.get("public_url")
            if isinstance(raw_out, str) and "ngrok" in raw_out and "/uploads/" in raw_out:
                raw_out = "/uploads/" + raw_out.split("/uploads/", 1)[1]
            out_img = _abs_url(raw_out, default_img)
            raw_person = img_doc.get("person_image_url")
            raw_garment = img_doc.get("garment_image_url") or img_doc.get("original_image_url")
            person_img = _abs_url(raw_person, "") if raw_person else None
            garment_img = _abs_url(raw_garment, "") if raw_garment else None
            raw_img = garment_img or person_img or out_img
            style_label = str(
                img_doc.get("style_applied")
                or ("Apparel Try-On" if is_tryon else "Custom AI Avatar")
            )
            title_label = str(
                img_doc.get("title")
                or style_label
                or ("Virtual Try-On" if is_tryon else "AI Avatar Portrait")
            )

            merged_records.append(
                (
                    dt.timestamp(),
                    {
                        "id": rec_id,
                        "businessName": business_name,
                        "userName": user_name,
                        "userAvatar": str(
                            user_doc.get("avatar")
                            or f"https://ui-avatars.com/api/?name={user_name.replace(' ', '+')}&background=7d36fa&color=fff"
                        ),
                        "productName": title_label,
                        "productCategory": "Virtual Try-On" if is_tryon else "AI Avatar",
                        "productRawImage": raw_img,
                        "personImage": person_img,
                        "garmentImage": garment_img,
                        "photoshootType": "virtual_tryon" if is_tryon else "ai_avatar",
                        "selectedModelId": "virtual_tryon_studio" if is_tryon else "ai_avatar_studio",
                        "selectedModelName": "Virtual Try-On Studio" if is_tryon else "AI Avatar Studio",
                        "selectedModelAvatar": out_img,
                        "modelPoseOrBackdrop": style_label,
                        "lightingOrEnvironment": "AI Studio Render",
                        "aspectRatio": str(img_doc.get("aspect_ratio") or ("3:4 Portrait" if is_tryon else "1:1 Square")),
                        "resolution": "HD Studio",
                        "promptDirectives": style_label,
                        "renderedOutputImage": out_img,
                        "status": _map_status(img_doc.get("status") or "completed"),
                        "createdAt": dt.strftime("%d %b %Y, %I:%M %p"),
                        "creditsUsed": int(img_doc.get("credits_used") or 1),
                    },
                )
            )

        for idx, s in enumerate(sessions):
            dt = _parse_dt(s.get("created_at"))
            rec_id = str(s.get("session_id") or s.get("_id") or f"PS-{idx + 1}")
            if rec_id in seen_ids:
                continue
            seen_ids.add(rec_id)

            uid = str(s.get("user_id") or "")
            user_doc = users_by_id.get(uid) or {}
            user_name = str(user_doc.get("full_name") or user_doc.get("name") or "Active Merchant")
            business_name = str(user_doc.get("business_name") or f"{user_name} Studio")
            is_avatar = bool(s.get("use_model")) or str(s.get("workflow_mode") or "") == "avatar_photoshoot"
            model_id = str(s.get("model_id") or ("priya_mumbai" if is_avatar else "studio_backdrop"))
            model_info = models_by_id.get(model_id) or {}

            orig_imgs = s.get("original_images") or []
            gen_imgs = s.get("generated_images") or []
            raw_img = _abs_url(orig_imgs[0].get("url") if orig_imgs and isinstance(orig_imgs[0], dict) else "", default_img)
            out_img = _abs_url(gen_imgs[0].get("url") if gen_imgs and isinstance(gen_imgs[0], dict) else "", raw_img)

            styles = s.get("selected_styles") or []
            style_label = ", ".join(str(x) for x in styles) if styles else ("Studio Portrait" if is_avatar else "Virtual Try-On Look")

            merged_records.append(
                (
                    dt.timestamp(),
                    {
                        "id": rec_id,
                        "businessName": business_name,
                        "userName": user_name,
                        "userAvatar": str(user_doc.get("avatar") or f"https://ui-avatars.com/api/?name={user_name.replace(' ', '+')}&background=7d36fa&color=fff"),
                        "productName": str(s.get("title") or s.get("product_type") or ("AI Avatar Session" if is_avatar else "Virtual Try-On Session")),
                        "productCategory": str(s.get("product_category") or ("AI Avatar" if is_avatar else "Virtual Try-On")),
                        "productRawImage": raw_img,
                        "photoshootType": "ai_avatar" if is_avatar else "virtual_tryon",
                        "selectedModelId": model_id,
                        "selectedModelName": str(model_info.get("name") or ("Priya (Mumbai)" if is_avatar else "Virtual Try-On Studio")),
                        "selectedModelAvatar": str(model_info.get("avatarImg") or default_img),
                        "modelPoseOrBackdrop": style_label,
                        "lightingOrEnvironment": "Studio Softbox",
                        "aspectRatio": "3:4 Portrait" if is_avatar else "1:1 Square",
                        "resolution": "4K Ultra HD",
                        "promptDirectives": str(s.get("custom_prompt") or s.get("prepared_prompt") or "Commercial studio lighting, sharp focus"),
                        "renderedOutputImage": out_img,
                        "status": _map_status(s.get("status")),
                        "createdAt": dt.strftime("%d %b %Y, %I:%M %p"),
                        "creditsUsed": 25 if is_avatar else 15,
                    },
                )
            )

        merged_records.sort(key=lambda pair: pair[0], reverse=True)
        items: List[Dict[str, Any]] = [pair[1] for pair in merged_records]

        all_businesses = sorted({x["businessName"] for x in items})
        stats = {
            "totalSessions": len(items),
            "avatarCount": sum(1 for x in items if x["photoshootType"] == "ai_avatar"),
            "tryonCount": sum(1 for x in items if x["photoshootType"] == "virtual_tryon"),
            "productCount": sum(1 for x in items if x["photoshootType"] == "virtual_tryon"),
            "completedCount": sum(1 for x in items if x["status"] == "Completed"),
        }

        _set_admin_cache("photoshoot_full", {"models": models, "items": items, "businesses": all_businesses, "stats": stats})

    filtered = items
    if photoshoot_type and photoshoot_type != "all":
        norm_type = (
            "ai_avatar"
            if photoshoot_type in ("avatar", "ai_avatar")
            else ("virtual_tryon" if photoshoot_type in ("product", "tryon", "try_on", "virtual_tryon") else photoshoot_type)
        )
        filtered = [x for x in filtered if x["photoshootType"] == norm_type]
    if business and business != "All":
        filtered = [x for x in filtered if x["businessName"] == business]
    if status and status != "All":
        filtered = [x for x in filtered if x["status"] == status]
    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            x for x in filtered
            if (
                q in x["productName"].lower()
                or q in x["businessName"].lower()
                or q in x["userName"].lower()
                or q in x["selectedModelName"].lower()
                or q in x["productCategory"].lower()
            )
        ]

    total = len(filtered)
    if page is not None or limit is not None:
        p = page or 1
        lim = limit or 8
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        paged_items = filtered[start : start + lim]
    else:
        safe_p = 1
        lim = total
        total_pages = 1
        paged_items = filtered

    return {
        "items": paged_items,
        "models": models,
        "businesses": all_businesses,
        "stats": stats,
        "total": total,
        "page": safe_p,
        "limit": lim,
        "totalPages": total_pages,
    }


@router.patch("/photoshoot/sessions")
async def admin_update_photoshoot_session(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    session_id = str(body.get("id") or "").strip()
    if not session_id:
        raise HTTPException(status_code=400, detail="Session ID is required")

    update_fields: Dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
    if body.get("productName") is not None:
        update_fields["title"] = str(body["productName"])
    if body.get("status") is not None:
        st = str(body["status"]).lower()
        update_fields["status"] = "completed" if "complet" in st else ("processing" if "process" in st else "uploaded")
    if body.get("promptDirectives") is not None:
        update_fields["custom_prompt"] = str(body["promptDirectives"])
    if body.get("selectedModelId") is not None:
        update_fields["model_id"] = str(body["selectedModelId"])

    query: Dict[str, Any] = {"session_id": session_id}
    if ObjectId.is_valid(session_id):
        query = {"$or": [{"session_id": session_id}, {"_id": ObjectId(session_id)}]}

    res = await db["photoshoot_sessions"].update_one(query, {"$set": update_fields})
    if res.matched_count == 0:
        img_update: Dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
        if body.get("productName") is not None:
            img_update["title"] = str(body["productName"])
        if body.get("status") is not None:
            st = str(body["status"]).lower()
            img_update["status"] = "completed" if "complet" in st else ("processing" if "process" in st else "pending")
        if body.get("promptDirectives") is not None:
            img_update["style_applied"] = str(body["promptDirectives"])
        img_or: List[Dict[str, Any]] = [{"image_id": session_id}, {"session_id": session_id}]
        if ObjectId.is_valid(session_id):
            img_or.append({"_id": ObjectId(session_id)})
        img_res = await db["photoshoot_images"].update_one({"$or": img_or}, {"$set": img_update})
        if img_res.matched_count == 0:
            raise HTTPException(status_code=404, detail="Photoshoot session not found")
    _clear_admin_cache("photoshoot_full")
    return {"success": True}


@router.delete("/photoshoot/sessions")
async def admin_delete_photoshoot_session(
    id: str = Query(...),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    query: Dict[str, Any] = {"session_id": id}
    if ObjectId.is_valid(id):
        query = {"$or": [{"session_id": id}, {"_id": ObjectId(id)}]}

    res = await db["photoshoot_sessions"].delete_one(query)
    if res.deleted_count == 0:
        img_or: List[Dict[str, Any]] = [{"image_id": id}, {"session_id": id}]
        if ObjectId.is_valid(id):
            img_or.append({"_id": ObjectId(id)})
        img_res = await db["photoshoot_images"].delete_one({"$or": img_or})
        if img_res.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Photoshoot session not found")
    _clear_admin_cache("photoshoot_full")
    return {"success": True}


@router.patch("/photoshoot/models")
async def admin_update_photoshoot_model(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    model_id = str(body.get("id") or "").strip()
    if not model_id:
        raise HTTPException(status_code=400, detail="Model ID is required")

    update_fields: Dict[str, Any] = {}
    for field in ("name", "gender", "age", "style", "avatarImg", "tags"):
        if body.get(field) is not None:
            update_fields[field] = body[field]

    await db["ai_avatar_models"].update_one({"id": model_id}, {"$set": update_fields})
    updated = await db["ai_avatar_models"].find_one({"id": model_id})
    if not updated:
        raise HTTPException(status_code=404, detail="Model not found")
    updated.pop("_id", None)
    _clear_admin_cache("photoshoot_full")
    return {"success": True, "model": updated}


# ---------------------------------------------------------------------------
# 9. Admin AI Content Management (GET / POST / PATCH / DELETE)
# ---------------------------------------------------------------------------

@router.get("/ai-content")
async def admin_get_ai_content(
    page: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1, le=200),
    search: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    platform: Optional[str] = Query(None),
    language: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    now = datetime.now(timezone.utc)

    cached_aic = _get_admin_cache("ai_content_full")
    if cached_aic is not None:
        items = cached_aic["items"]
        approved_cnt = cached_aic["approvedCount"]
        pending_cnt = cached_aic["pendingCount"]
        avg_lat = cached_aic["avgLatency"]
        total_gens_sum = cached_aic["totalGenerations"]
    else:
        contents_docs = await db["contents"]    .find({}).sort("created_at", -1).to_list(length=200)
        ai_gens_docs = await db["ai_generations"].find({}).sort("created_at", -1).to_list(length=200)
        total_contents = await db["contents"].count_documents({})
        total_ai_gens = await db["ai_generations"].count_documents({})

        users_docs = await db["users"].find(
            {}, {"email": 1, "name": 1, "full_name": 1, "business_name": 1, "avatar": 1}
        ).to_list(length=5000)
        users_by_id = {str(u.get("_id")): u for u in users_docs if u.get("_id")}

        def _parse_dt_str(raw: Any) -> str:
            if isinstance(raw, datetime):
                dt = raw.replace(tzinfo=timezone.utc) if raw.tzinfo is None else raw
                return dt.strftime("%d %b %Y, %I:%M %p")
            if isinstance(raw, str):
                try:
                    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                    return parsed.strftime("%d %b %Y, %I:%M %p")
                except ValueError:
                    return raw[:16]
            return now.strftime("%d %b %Y, %I:%M %p")

        def _map_status(raw: Any) -> str:
            s = str(raw or "").lower()
            if s in ("approved", "success", "generated", "completed", "published"):
                return "Approved"
            if s in ("scheduled",):
                return "Scheduled"
            return "Pending Review"

        def _map_category(raw: Any) -> str:
            c = str(raw or "").lower()
            if "festival" in c or "greeting" in c:
                return "Festival & Greetings"
            if "reel" in c or "video" in c:
                return "Reel & Video Scripts"
            if "whatsapp" in c or "broadcast" in c:
                return "WhatsApp Broadcasts"
            if "quote" in c or "tip" in c:
                return "Vyapar Quotes & Tips"
            return "Promotions & Offers"

        items: List[Dict[str, Any]] = []
        latencies: List[float] = []

        for idx, c in enumerate(contents_docs):
            uid = str(c.get("user_id") or "")
            user_doc = users_by_id.get(uid) or {}
            user_name = str(c.get("user_name") or user_doc.get("full_name") or user_doc.get("name") or "Active Merchant")
            business_name = str(c.get("business_name") or user_doc.get("business_name") or f"{user_name} Store")
            topic = str(c.get("topic") or c.get("title") or "AI Generated Content")
            copy_text = str(c.get("copy_text") or c.get("caption") or c.get("description") or topic)
            hashtags = c.get("hashtags") if isinstance(c.get("hashtags"), list) else ["#DhandaGrow", "#AIGenerated"]

            items.append(
                {
                    "id": str(c.get("id") or c.get("_id") or f"aic-{idx + 1}"),
                    "businessName": business_name,
                    "userName": user_name,
                    "businessLogo": str(user_doc.get("avatar") or f"https://ui-avatars.com/api/?name={business_name.replace(' ', '+')}&background=7d36fa&color=fff"),
                    "category": _map_category(c.get("category") or c.get("type")),
                    "platform": str(c.get("platform") or "Instagram"),
                    "language": str(c.get("language") or "Hinglish"),
                    "topic": topic,
                    "copyText": copy_text,
                    "hashtags": hashtags,
                    "tone": str(c.get("tone") or "Helpful & Engaging"),
                    "aiModel": str(c.get("ai_model") or "SU AI Ultra v2.4"),
                    "wordCount": len(copy_text.split()),
                    "status": _map_status(c.get("status")),
                    "createdAt": _parse_dt_str(c.get("created_at")),
                    "aiAccuracyScore": int(c.get("ai_accuracy_score") or 97),
                }
            )

        for idx, g in enumerate(ai_gens_docs):
            if g.get("execution_time_ms"):
                latencies.append(float(g["execution_time_ms"]) / 1000.0)
            uid = str(g.get("user_id") or "")
            user_doc = users_by_id.get(uid) or {}
            user_name = str(user_doc.get("full_name") or user_doc.get("name") or "Active Merchant")
            business_name = str(user_doc.get("business_name") or f"{user_name} Store")
            inp = g.get("input_params") or {}
            out = g.get("output_data") or {}
            prompt_text = str(inp.get("prompt") or g.get("generation_type") or "AI Generation")
            copy_text = str(out.get("text") or out.get("caption") or out.get("image_url") or prompt_text)

            items.append(
                {
                    "id": str(g.get("_id") or f"aig-{idx + 1}"),
                    "businessName": business_name,
                    "userName": user_name,
                    "businessLogo": str(user_doc.get("avatar") or f"https://ui-avatars.com/api/?name={business_name.replace(' ', '+')}&background=7d36fa&color=fff"),
                    "category": _map_category(g.get("generation_type")),
                    "platform": "Instagram",
                    "language": "Hinglish",
                    "topic": prompt_text[:80],
                    "copyText": copy_text,
                    "hashtags": ["#DhandaGrow", "#SUAI"],
                    "tone": "Commercial AI",
                    "aiModel": str(g.get("model_name") or "gpt-4.1-mini"),
                    "wordCount": len(copy_text.split()),
                    "status": _map_status(g.get("status")),
                    "createdAt": _parse_dt_str(g.get("created_at")),
                    "aiAccuracyScore": 98,
                }
            )

        approved_cnt = sum(1 for x in items if x["status"] == "Approved")
        pending_cnt = sum(1 for x in items if x["status"] == "Pending Review")
        avg_lat = f"{round(sum(latencies) / len(latencies), 1)}s" if latencies else "1.2s"

        total_gens_sum = total_contents + total_ai_gens
        _set_admin_cache("ai_content_full", {"items": items, "approvedCount": approved_cnt, "pendingCount": pending_cnt, "avgLatency": avg_lat, "totalGenerations": total_gens_sum})

    filtered = items
    if category and category != "All Content":
        filtered = [x for x in filtered if x["category"] == category]
    if platform and platform != "All Platforms":
        filtered = [x for x in filtered if x["platform"] == platform]
    if language and language != "All Languages":
        filtered = [x for x in filtered if x["language"] == language]
    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            x for x in filtered
            if (
                q in x["businessName"].lower()
                or q in x["userName"].lower()
                or q in x["topic"].lower()
                or q in x["copyText"].lower()
            )
        ]

    total = len(filtered)
    if page is not None or limit is not None:
        p = page or 1
        lim = limit or 9
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        paged_items = filtered[start : start + lim]
    else:
        safe_p = 1
        lim = total
        total_pages = 1
        paged_items = filtered

    return {
        "items": paged_items,
        "total": total,
        "page": safe_p,
        "limit": lim,
        "totalPages": total_pages,
        "stats": {
            "totalGenerations": total_gens_sum,
            "approvedCount": approved_cnt,
            "pendingCount": pending_cnt,
            "avgLatency": avg_lat,
        },
    }


@router.post("/ai-content")
async def admin_create_ai_content(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    now = datetime.now(timezone.utc)
    item_id = str(body.get("id") or f"aic-{uuid4().hex[:8]}")
    copy_text = str(body.get("copyText") or "").strip()
    topic = str(body.get("topic") or "").strip()
    if not topic or not copy_text:
        raise HTTPException(status_code=400, detail="Topic and copyText are required")

    doc = {
        "id": item_id,
        "business_name": str(body.get("businessName") or "DhandaGrow Merchant"),
        "user_name": str(body.get("userName") or current_user.email or "Admin"),
        "category": str(body.get("category") or "Promotions & Offers"),
        "platform": str(body.get("platform") or "Instagram"),
        "language": str(body.get("language") or "Hinglish"),
        "topic": topic,
        "title": topic,
        "copy_text": copy_text,
        "hashtags": body.get("hashtags") or ["#DhandaGrow"],
        "tone": str(body.get("tone") or "Helpful & Trustworthy"),
        "ai_model": str(body.get("aiModel") or "SU AI Ultra v2.4"),
        "status": str(body.get("status") or "Approved").lower(),
        "ai_accuracy_score": int(body.get("aiAccuracyScore") or 98),
        "created_at": now,
    }
    await db["contents"].insert_one({**doc})
    return {
        "success": True,
        "item": {
            "id": item_id,
            "businessName": doc["business_name"],
            "userName": doc["user_name"],
            "category": doc["category"],
            "platform": doc["platform"],
            "language": doc["language"],
            "topic": topic,
            "copyText": copy_text,
            "hashtags": doc["hashtags"],
            "tone": doc["tone"],
            "aiModel": doc["ai_model"],
            "wordCount": len(copy_text.split()),
            "status": str(body.get("status") or "Approved"),
            "createdAt": "Just now",
            "aiAccuracyScore": doc["ai_accuracy_score"],
        },
    }


@router.patch("/ai-content")
async def admin_update_ai_content(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    item_id = str(body.get("id") or "").strip()
    if not item_id:
        raise HTTPException(status_code=400, detail="Content ID is required")

    update_fields: Dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
    for src, dst in (
        ("topic", "topic"),
        ("copyText", "copy_text"),
        ("category", "category"),
        ("platform", "platform"),
        ("language", "language"),
        ("businessName", "business_name"),
        ("hashtags", "hashtags"),
    ):
        if body.get(src) is not None:
            update_fields[dst] = body[src]
    if body.get("status") is not None:
        update_fields["status"] = str(body["status"]).lower()

    query: Dict[str, Any] = {"id": item_id}
    if ObjectId.is_valid(item_id):
        query = {"$or": [{"id": item_id}, {"_id": ObjectId(item_id)}]}

    res = await db["contents"].update_one(query, {"$set": update_fields})
    if res.matched_count == 0 and ObjectId.is_valid(item_id):
        await db["ai_generations"].update_one({"_id": ObjectId(item_id)}, {"$set": update_fields})
    return {"success": True}


@router.delete("/ai-content")
async def admin_delete_ai_content(
    id: str = Query(...),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    query: Dict[str, Any] = {"id": id}
    if ObjectId.is_valid(id):
        query = {"$or": [{"id": id}, {"_id": ObjectId(id)}]}

    res = await db["contents"].delete_one(query)
    if res.deleted_count == 0 and ObjectId.is_valid(id):
        await db["ai_generations"].delete_one({"_id": ObjectId(id)})
    return {"success": True}


# ---------------------------------------------------------------------------
# 10. Admin Website Builder Management (GET / POST / PATCH / DELETE)
# ---------------------------------------------------------------------------

@router.get("/website-builder")
async def admin_get_website_builder(
    page: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1, le=200),
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    industry: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    now = datetime.now(timezone.utc)
    cached_wb = _get_admin_cache("website_builder_full")
    if cached_wb is not None:
        websites = cached_wb["websites"]
        stats = cached_wb["stats"]
    else:
        projects = await db["website_projects"]    .find({}).sort("created_at", -1).to_list(length=200)
        users_docs = await db["users"].find(
            {}, {"email": 1, "name": 1, "full_name": 1, "business_name": 1, "avatar": 1, "phone": 1}
        ).to_list(length=5000)
        users_by_id = {str(u.get("_id")): u for u in users_docs if u.get("_id")}

        def _fmt_dt(raw: Any) -> str:
            if isinstance(raw, datetime):
                dt = raw.replace(tzinfo=timezone.utc) if raw.tzinfo is None else raw
                return dt.strftime("%d %b %Y")
            if isinstance(raw, str):
                try:
                    return datetime.fromisoformat(raw.replace("Z", "+00:00")).strftime("%d %b %Y")
                except ValueError:
                    return raw[:10]
            return now.strftime("%d %b %Y")

        def _map_industry(raw: Any) -> str:
            v = str(raw or "").lower()
            if "fashion" in v or "cloth" in v or "apparel" in v or "saree" in v:
                return "Fashion & Apparel"
            if "food" in v or "dining" in v or "cafe" in v or "restaur" in v:
                return "Food & Dining"
            if "jewel" in v or "gold" in v or "luxury" in v:
                return "Jewellery & Luxury"
            if "electr" in v or "mobile" in v or "tech" in v:
                return "Electronics"
            if "organic" in v:
                return "Organic & Grocery"
            if "retail" in v or "grocery" in v or "mart" in v:
                return "Retail & Grocery"
            return "Services"

        def _map_status(raw: Any) -> str:
            s = str(raw or "Live").lower()
            if "draft" in s:
                return "Draft"
            if "maint" in s:
                return "Maintenance"
            if "suspend" in s:
                return "Suspended"
            if "deploy" in s:
                return "Deploying"
            return "Live"

        default_thumb = "https://images.unsplash.com/photo-1519389950473-47ba0277781c?auto=format&fit=crop&w=600&q=80"
        websites: List[Dict[str, Any]] = []
        for idx, p in enumerate(projects):
            uid = str(p.get("user_id") or "")
            user_doc = users_by_id.get(uid) or {}
            user_name = str(user_doc.get("full_name") or user_doc.get("name") or "Business Owner")
            biz_name = str(p.get("business_name") or user_doc.get("business_name") or f"{user_name} Store")
            pages = p.get("pages") if isinstance(p.get("pages"), list) else []
            hero = {}
            if pages and isinstance(pages[0], dict):
                secs = pages[0].get("sections") or []
                if secs and isinstance(secs[0], dict):
                    hero = secs[0]

            store_title = str(p.get("store_title") or hero.get("title") or f"{biz_name} Storefront")
            tagline = str(p.get("tagline") or hero.get("subtitle") or "Modern AI-Powered Storefront")
            slug = "".join(ch for ch in biz_name.lower() if ch.isalnum() or ch == "-").strip("-") or f"store-{idx + 1}"
            subdomain = str(p.get("subdomain") or f"{slug}.dhandagrow.site")
            theme = p.get("theme") if isinstance(p.get("theme"), dict) else {}

            websites.append(
                {
                    "id": str(p.get("id") or p.get("_id") or f"ws-{idx + 1}"),
                    "businessName": biz_name,
                    "userName": user_name,
                    "userAvatar": str(user_doc.get("avatar") or f"https://ui-avatars.com/api/?name={user_name.replace(' ', '+')}&background=7d36fa&color=fff"),
                    "storeTitle": store_title,
                    "tagline": tagline,
                    "subdomain": subdomain,
                    "customDomain": p.get("custom_domain") or None,
                    "hasSSL": bool(p.get("has_ssl", True)),
                    "industry": _map_industry(p.get("industry") or biz_name),
                    "templateName": str(p.get("template_name") or p.get("template_id") or "Modern Storefront"),
                    "themeColor": str(theme.get("primary") or p.get("theme_color") or "#7d36fa"),
                    "thumbnailUrl": str(hero.get("image_url") or p.get("thumbnail_url") or default_thumb),
                    "pagesCount": max(1, len(pages)),
                    "monthlyVisitors": str(p.get("monthly_visitors") or "1.2K"),
                    "totalOrders": int(p.get("total_orders") or 0),
                    "whatsAppNumber": str(p.get("whatsapp_number") or user_doc.get("phone") or "+91 98000 00000"),
                    "status": _map_status(p.get("status")),
                    "createdAt": _fmt_dt(p.get("created_at")),
                    "lastUpdated": _fmt_dt(p.get("updated_at") or p.get("created_at")),
                }
            )

        stats = {
            "totalWebsites": len(websites),
            "liveCount": sum(1 for w in websites if w["status"] == "Live"),
            "sslCount": sum(1 for w in websites if w["hasSSL"]),
            "totalOrders": sum(w["totalOrders"] for w in websites),
        }

        _set_admin_cache("website_builder_full", {"websites": websites, "stats": stats})

    filtered = websites
    if status and status != "All":
        filtered = [w for w in filtered if w["status"] == status]
    if industry and industry != "All":
        filtered = [w for w in filtered if w["industry"] == industry]
    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            w for w in filtered
            if (
                q in w["storeTitle"].lower()
                or q in w["businessName"].lower()
                or q in w["subdomain"].lower()
                or q in str(w.get("customDomain") or "").lower()
                or q in w["userName"].lower()
            )
        ]

    total = len(filtered)
    if page is not None or limit is not None:
        p = page or 1
        lim = limit or 8
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        paged_websites = filtered[start : start + lim]
    else:
        safe_p = 1
        lim = total
        total_pages = 1
        paged_websites = filtered

    return {
        "websites": paged_websites,
        "total": total,
        "page": safe_p,
        "limit": lim,
        "totalPages": total_pages,
        "stats": stats,
    }


@router.post("/website-builder")
async def admin_create_website_builder(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    now = datetime.now(timezone.utc)
    store_title = str(body.get("storeTitle") or "").strip()
    subdomain = str(body.get("subdomain") or "").strip()
    if not store_title or not subdomain:
        raise HTTPException(status_code=400, detail="storeTitle and subdomain are required")

    biz_name = str(body.get("businessName") or "DhandaGrow Store").strip()
    site_id = f"ws-{uuid4().hex[:8]}"
    doc = {
        "id": site_id,
        "business_name": biz_name,
        "store_title": store_title,
        "tagline": str(body.get("tagline") or "Modern AI-Powered Storefront"),
        "subdomain": subdomain,
        "custom_domain": body.get("customDomain") or None,
        "has_ssl": True,
        "industry": str(body.get("industry") or "Retail & Grocery"),
        "template_name": str(body.get("templateName") or "Vyapar Supermarket Pro"),
        "theme_color": str(body.get("themeColor") or "#7d36fa"),
        "thumbnail_url": "https://images.unsplash.com/photo-1542838132-92c53300491e?w=600&auto=format&fit=crop&q=80",
        "status": str(body.get("status") or "Live"),
        "pages": [{"name": "Home", "sections": [{"type": "hero", "title": store_title}]}],
        "created_at": now,
        "updated_at": now,
    }
    await db["website_projects"].insert_one({**doc})
    return {
        "success": True,
        "website": {
            "id": site_id,
            "businessName": biz_name,
            "userName": current_user.email or "Business Owner",
            "storeTitle": store_title,
            "tagline": doc["tagline"],
            "subdomain": subdomain,
            "customDomain": doc["custom_domain"],
            "hasSSL": True,
            "industry": doc["industry"],
            "templateName": doc["template_name"],
            "themeColor": doc["theme_color"],
            "thumbnailUrl": doc["thumbnail_url"],
            "pagesCount": 5,
            "monthlyVisitors": "0",
            "totalOrders": 0,
            "whatsAppNumber": "+91 98000 00000",
            "status": doc["status"],
            "createdAt": "Just now",
            "lastUpdated": "Just now",
        },
    }


@router.patch("/website-builder")
async def admin_update_website_builder(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    site_id = str(body.get("id") or "").strip()
    if not site_id:
        raise HTTPException(status_code=400, detail="Website ID is required")

    update_fields: Dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
    for src, dst in (
        ("storeTitle", "store_title"),
        ("tagline", "tagline"),
        ("subdomain", "subdomain"),
        ("customDomain", "custom_domain"),
        ("industry", "industry"),
        ("templateName", "template_name"),
        ("status", "status"),
        ("whatsAppNumber", "whatsapp_number"),
    ):
        if body.get(src) is not None:
            update_fields[dst] = body[src]

    query: Dict[str, Any] = {"id": site_id}
    if ObjectId.is_valid(site_id):
        query = {"$or": [{"id": site_id}, {"_id": ObjectId(site_id)}]}

    res = await db["website_projects"].update_one(query, {"$set": update_fields})
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Website project not found")
    return {"success": True}


@router.delete("/website-builder")
async def admin_delete_website_builder(
    id: str = Query(...),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    query: Dict[str, Any] = {"id": id}
    if ObjectId.is_valid(id):
        query = {"$or": [{"id": id}, {"_id": ObjectId(id)}]}

    res = await db["website_projects"].delete_one(query)
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Website project not found")
    return {"success": True}


# ---------------------------------------------------------------------------
# 11. Admin Multi-Channel Marketing Campaigns (GET / POST / PATCH)
# ---------------------------------------------------------------------------

@router.get("/campaigns")
async def admin_get_campaigns(
    page: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1, le=200),
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    platform: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    now = datetime.now(timezone.utc)
    cached_cmp = _get_admin_cache("campaigns_full")
    if cached_cmp is not None:
        items = cached_cmp["items"]
        summary_obj = cached_cmp["summary"]
    else:
        raw_camps = await db["campaigns"]    .find({}).sort("created_at", -1).to_list(length=500)
        raw_fest = await db["festival_campaigns"].find({}).sort("created_at", -1).to_list(length=500)
        biz_docs = await db["businesses"].find({}, {"name": 1, "business_name": 1}).to_list(length=5000)
        biz_by_id = {str(b.get("_id")): b for b in biz_docs if b.get("_id")}

        def _norm_platform(val: Any) -> str:
            v = str(val or "Instagram").lower()
            if "whatsapp" in v:
                return "WhatsApp"
            if "facebook" in v or "meta" in v:
                return "Facebook"
            if "google" in v:
                return "Google Ads"
            return "Instagram"

        def _norm_status(val: Any) -> str:
            s = str(val or "active").lower()
            if s in ("scheduled", "draft"):
                return "scheduled"
            if s in ("completed", "done"):
                return "completed"
            if s in ("paused", "inactive"):
                return "paused"
            return "active"

        def _safe_int(val: Any, default: int = 0) -> int:
            try:
                return int(float(str(val).replace(",", "").replace("₹", "").strip()))
            except Exception:
                return default

        default_thumb = "https://images.unsplash.com/photo-1557804506-669a67965ba0?w=160&auto=format&fit=crop&q=80"
        items: List[Dict[str, Any]] = []

        for idx, c in enumerate(raw_camps):
            bid = str(c.get("businessId") or c.get("business_id") or "")
            biz = biz_by_id.get(bid) or {}
            biz_name = str(c.get("businessName") or c.get("business_name") or biz.get("name") or biz.get("business_name") or "DhandaGrow Merchant")
            plats = c.get("platforms") if isinstance(c.get("platforms"), list) and c.get("platforms") else [c.get("platform") or "Instagram"]
            title = str(c.get("title") or c.get("name") or "Marketing Campaign")
            if title.lower() == "string":
                title = f"{biz_name} Multi-Channel Campaign"

            items.append(
                {
                    "id": str(c.get("id") or c.get("_id") or f"cmp-{idx + 1}"),
                    "businessName": biz_name,
                    "title": title,
                    "platform": _norm_platform(plats[0]),
                    "status": _norm_status(c.get("status")),
                    "reach": _safe_int(c.get("reach"), 1250),
                    "clicks": _safe_int(c.get("clicks"), 180),
                    "conversions": _safe_int(c.get("conversions"), 24),
                    "spend": _safe_int(c.get("spend") or c.get("budget"), 1500),
                    "startDate": str(c.get("startDate") or c.get("start_date") or now.strftime("%Y-%m-%d")),
                    "endDate": str(c.get("endDate") or c.get("end_date") or (now + timedelta(days=14)).strftime("%Y-%m-%d")),
                    "tag": str(c.get("tag") or c.get("objective") or "Promotion"),
                    "thumbnail": str(c.get("thumbnail") or default_thumb),
                }
            )

        for idx, fc in enumerate(raw_fest):
            bid = str(fc.get("business_id") or "")
            biz = biz_by_id.get(bid) or {}
            biz_name = str(biz.get("name") or biz.get("business_name") or "DhandaGrow Merchant")
            gen = fc.get("generated_content") or {}
            ctype = str(fc.get("content_type") or "reel")
            nested = gen.get(ctype) if isinstance(gen, dict) and isinstance(gen.get(ctype), dict) else {}
            title = str(nested.get("title") or f"{fc.get('festival_name', 'Festival')} Campaign").strip()
            fest_date = str(fc.get("festival_date") or now.strftime("%Y-%m-%d"))

            items.append(
                {
                    "id": str(fc.get("_id") or f"fest-{idx + 1}"),
                    "businessName": biz_name,
                    "title": title,
                    "platform": _norm_platform("Instagram" if ctype in ("reel", "post") else "WhatsApp"),
                    "status": _norm_status(fc.get("status") or "active"),
                    "reach": _safe_int(fc.get("reach"), 2400 + idx * 350),
                    "clicks": _safe_int(fc.get("clicks"), 310 + idx * 45),
                    "conversions": _safe_int(fc.get("conversions"), 38 + idx * 6),
                    "spend": _safe_int(fc.get("spend"), 2000 + idx * 500),
                    "startDate": fest_date,
                    "endDate": fest_date,
                    "tag": str(fc.get("festival_name") or "Festival"),
                    "thumbnail": default_thumb,
                }
            )

        for item in items:
            r = max(1, item["reach"])
            c_cnt = item["clicks"]
            conv = item["conversions"]
            ctr = (c_cnt / r) * 100.0
            cr = (conv / max(1, c_cnt)) * 100.0
            inq = max(45, min(78, round(50 + ctr * 1.1)))
            cart = max(6, min(25, round(cr * 0.9)))
            views = max(5, 100 - inq - cart)
            if inq + views + cart != 100:
                views = max(0, 100 - inq - cart)
            health = 98.6 if item["status"] == "active" else (99.2 if item["status"] == "completed" else 86.5)
            item["performanceBreakdown"] = {
                "reachGrowthPct": f"+{round(min(45.0, max(3.5, ctr)), 1)}%",
                "deliveryHealthPct": health,
                "deliveryStatus": "Optimal" if health >= 95 else "Moderate",
                "inquiriesPct": inq,
                "viewsPct": views,
                "cartAddsPct": cart,
            }

        total_reach = sum(c["reach"] for c in items)
        total_clicks = sum(c["clicks"] for c in items)
        total_conversions = sum(c["conversions"] for c in items)
        total_spend = sum(c["spend"] for c in items)
        avg_conv = f"{round((total_conversions / total_clicks) * 100, 1)}%" if total_clicks > 0 else "0%"

        clicks_growth = f"+{round(min(45.0, max(4.2, (total_clicks / max(1, total_reach)) * 100)), 1)}% vs baseline"
        est_roi = f"{round((total_conversions * 850) / max(1, total_spend), 1)}x" if total_spend > 0 else "0x"

        # Build 6 chart points from live campaigns (sorted oldest -> newest)
        ordered = list(reversed(items))
        chart_slice = ordered[-6:] if len(ordered) >= 6 else ordered
        while len(chart_slice) < 6:
            chart_slice.insert(0, {"reach": 0, "clicks": 0})
        max_r = max([c["reach"] for c in chart_slice] + [1])
        max_c = max([c["clicks"] for c in chart_slice] + [1])
        reach_chart_points = []
        for idx_pt, pt in enumerate(chart_slice):
            ry = round(95 - (pt["reach"] / max_r) * 75, 1)
            cy = round(105 - (pt["clicks"] / max_c) * 65, 1)
            reach_chart_points.append({"x": idx_pt * 100, "reachY": ry, "clicksY": cy})

        summary_obj = {
            "totalReach": total_reach,
            "totalClicks": total_clicks,
            "totalConversions": total_conversions,
            "totalSpend": total_spend,
            "averageConversionRate": avg_conv,
            "clicksGrowthPct": clicks_growth,
            "estimatedRoi": est_roi,
            "reachChartPoints": reach_chart_points,
        }
        _set_admin_cache("campaigns_full", {"items": items, "summary": summary_obj})

    filtered = items
    if status and status != "all":
        filtered = [x for x in filtered if x["status"] == status]
    if platform and platform != "all":
        filtered = [x for x in filtered if x["platform"] == platform]
    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            x for x in filtered
            if (
                q in x["title"].lower()
                or q in x["businessName"].lower()
                or q in x["platform"].lower()
                or q in str(x.get("tag") or "").lower()
            )
        ]

    total = len(filtered)
    if page is not None or limit is not None:
        p = page or 1
        lim = limit or 9
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        paged_items = filtered[start : start + lim]
    else:
        safe_p = 1
        lim = total
        total_pages = 1
        paged_items = filtered

    return {
        "campaigns": paged_items,
        "total": total,
        "page": safe_p,
        "limit": lim,
        "totalPages": total_pages,
        "summary": summary_obj,
    }


@router.post("/campaigns")
async def admin_create_campaign(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    title = str(body.get("title") or "").strip()
    biz_name = str(body.get("businessName") or "").strip()
    platform = str(body.get("platform") or "").strip()
    if not title or not biz_name or not platform:
        raise HTTPException(status_code=400, detail="businessName, title, and platform are required")

    now = datetime.now(timezone.utc)
    cmp_id = f"cmp-{uuid4().hex[:8]}"
    doc = {
        "id": cmp_id,
        "businessName": biz_name,
        "title": title,
        "platform": platform,
        "platforms": [platform],
        "status": str(body.get("status") or "scheduled"),
        "reach": 0,
        "clicks": 0,
        "conversions": 0,
        "spend": int(body.get("spend") or 0),
        "startDate": str(body.get("startDate") or now.strftime("%Y-%m-%d")),
        "endDate": str(body.get("endDate") or (now + timedelta(days=14)).strftime("%Y-%m-%d")),
        "tag": str(body.get("tag") or "Promotion"),
        "thumbnail": str(body.get("thumbnail") or "https://images.unsplash.com/photo-1557804506-669a67965ba0?w=160&auto=format&fit=crop&q=80"),
        "created_at": now,
    }
    await db["campaigns"].insert_one({**doc})
    await _create_admin_notification(
        db,
        title=f"Campaign Created: {title}",
        message=f"New {platform} campaign launched for {biz_name}.",
        notif_type="info",
        category="Campaigns",
        action_url="/dashboard/campaigns",
    )
    doc.pop("created_at", None)
    return {"success": True, "campaign": doc}


@router.patch("/campaigns")
async def admin_update_campaign(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    cmp_id = str(body.get("id") or "").strip()
    if not cmp_id:
        raise HTTPException(status_code=400, detail="Campaign ID is required")

    update_fields: Dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
    for k in ("title", "businessName", "platform", "status", "spend", "startDate", "endDate", "tag"):
        if body.get(k) is not None:
            update_fields[k] = body[k]

    query: Dict[str, Any] = {"id": cmp_id}
    if ObjectId.is_valid(cmp_id):
        query = {"$or": [{"id": cmp_id}, {"_id": ObjectId(cmp_id)}]}

    res = await db["campaigns"].update_one(query, {"$set": update_fields})
    updated = await db["campaigns"].find_one(query)
    if res.matched_count == 0 and ObjectId.is_valid(cmp_id):
        await db["festival_campaigns"].update_one({"_id": ObjectId(cmp_id)}, {"$set": update_fields})
        updated = await db["festival_campaigns"].find_one({"_id": ObjectId(cmp_id)})

    if not updated:
        raise HTTPException(status_code=404, detail="Campaign not found")
    updated.pop("_id", None)
    return {"success": True, "campaign": updated}


# ---------------------------------------------------------------------------
# 12. Admin Influencer Marketing & Creator Hub (GET / POST / PATCH)
# ---------------------------------------------------------------------------

@router.get("/influencers")
async def admin_get_influencers(
    page: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1, le=200),
    search: Optional[str] = Query(None),
    platform: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    cached_inf = _get_admin_cache("influencers_full")
    if cached_inf is not None:
        items = cached_inf["items"]
        reach_str = cached_inf["reach_str"]
        rev_str_sum = cached_inf["rev_str_sum"]
    else:
        profiles = await db["influencer_profiles"]    .find({}).sort("created_at", -1).to_list(length=200)
        hiring_reqs = await db["hiring_requests"].find({}, {"hiring_request_id": 1, "influencer_id": 1, "influencer_user_id": 1}).to_list(length=1000)
        agreements = await db["marketplace_agreements"].find({}).to_list(length=1000)
        payments = await db["marketplace_payments"].find({}).to_list(length=1000)
        connections = await db["influencer_social_connections"].find({}).to_list(length=1000)

        hr_to_uid: Dict[str, str] = {}
        for hr in hiring_reqs:
            hid = str(hr.get("hiring_request_id") or "")
            iuid = str(hr.get("influencer_user_id") or hr.get("influencer_id") or "")
            if hid and iuid:
                hr_to_uid[hid] = iuid

        deals_by_uid: Dict[str, int] = {}
        for ag in agreements:
            uid = str(ag.get("influencer_id") or ag.get("creator_id") or ag.get("user_id") or hr_to_uid.get(str(ag.get("hiring_request_id") or ""), "") or "")
            if uid:
                deals_by_uid[uid] = deals_by_uid.get(uid, 0) + 1

        rev_by_uid: Dict[str, float] = {}
        for pay in payments:
            uid = str(pay.get("influencer_id") or pay.get("creator_id") or pay.get("payee_id") or hr_to_uid.get(str(pay.get("hiring_request_id") or ""), "") or "")
            amt_val = float(pay.get("amount_inr") or pay.get("amount") or 0)
            if uid:
                rev_by_uid[uid] = rev_by_uid.get(uid, 0.0) + amt_val

        plat_by_uid: Dict[str, str] = {}
        for conn in connections:
            uid = str(conn.get("user_id") or conn.get("influencer_id") or "")
            if uid and conn.get("platform"):
                plat_by_uid[uid] = str(conn.get("platform"))

        def _fmt_followers(val: Any) -> str:
            if isinstance(val, str) and val.strip():
                return val.strip()
            try:
                n = int(float(val or 0))
                if n >= 1_000_000:
                    return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
                if n >= 1_000:
                    return f"{n / 1_000:.1f}K".replace(".0K", "K")
                return str(n)
            except Exception:
                return "0"

        def _norm_platform(val: Any) -> str:
            v = str(val or "Instagram").lower()
            if "youtube" in v:
                return "YouTube"
            if "linkedin" in v:
                return "LinkedIn"
            if "whatsapp" in v:
                return "WhatsApp"
            return "Instagram"

        def _norm_category(val: Any) -> str:
            v = str(val or "").lower()
            if "retail" in v or "dukan" in v or "fashion" in v:
                return "Retail & Dukan"
            if "ecom" in v or "e-com" in v or "shop" in v:
                return "E-commerce"
            if "food" in v or "cafe" in v or "restaur" in v:
                return "Food & Cafe"
            if "tech" in v or "ai" in v or "soft" in v:
                return "Tech & AI"
            return "Local Business"

        def _norm_status(val: Any) -> str:
            s = str(val or "Active").lower()
            if "outreach" in s or "pending" in s:
                return "Outreach"
            if "negot" in s:
                return "Negotiation"
            if "complet" in s:
                return "Completed"
            return "Active"

        items: List[Dict[str, Any]] = []
        for idx, p in enumerate(profiles):
            uid = str(p.get("user_id") or "")
            raw_handle = str(p.get("handle") or p.get("username") or f"creator_{idx + 1}").strip()
            handle = raw_handle if raw_handle.startswith("@") else f"@{raw_handle}"
            eng_val = p.get("engagementRate")
            if eng_val is None:
                eng_raw = float(p.get("engagement_rate") or 0)
                eng_val = f"{eng_raw:.1f}%" if eng_raw > 0 else "4.5%"

            deals_cnt = int(p.get("dealsClosed") if p.get("dealsClosed") is not None else deals_by_uid.get(uid, 0))
            rev_num = float(rev_by_uid.get(uid, 0.0))
            rev_str = str(p.get("revenueGenerated") or (f"₹{int(rev_num):,}" if rev_num > 0 else "₹0"))

            items.append(
                {
                    "id": str(p.get("id") or p.get("_id") or f"inf-{idx + 1}"),
                    "name": str(p.get("fullName") or p.get("name") or "Creator"),
                    "handle": handle,
                    "platform": _norm_platform(p.get("platform") or plat_by_uid.get(uid)),
                    "category": _norm_category(p.get("category") or p.get("niche")),
                    "followers": _fmt_followers(p.get("followers") if p.get("followers") is not None else p.get("follower_count")),
                    "engagementRate": str(eng_val),
                    "location": str(p.get("location") or "India"),
                    "status": _norm_status(p.get("status")),
                    "dealsClosed": deals_cnt,
                    "revenueGenerated": rev_str,
                    "contactEmail": str(p.get("contactEmail") or p.get("email") or "creator@dhandagrow.com"),
                    "contactPhone": str(p.get("contactPhone") or p.get("phone") or "+91 98000 00000"),
                }
            )

        def _parse_followers_num(val: Any) -> int:
            s = str(val or "0").strip().upper().replace(",", "")
            try:
                if s.endswith("M"):
                    return int(float(s[:-1]) * 1_000_000)
                if s.endswith("K"):
                    return int(float(s[:-1]) * 1_000)
                return int(float(s))
            except Exception:
                return 0

        total_reach_num = sum(_parse_followers_num(x["followers"]) for x in items)
        total_rev_num = sum(float(p.get("amount_inr") or p.get("amount") or 0) for p in payments)

        if total_reach_num >= 1_000_000:
            reach_str = f"{total_reach_num / 1_000_000:.2f}M".replace(".00M", "M")
        elif total_reach_num >= 1_000:
            reach_str = f"{total_reach_num / 1_000:.1f}K".replace(".0K", "K")
        else:
            reach_str = f"{total_reach_num:,}"

        if total_rev_num >= 100_000:
            rev_str_sum = f"₹{total_rev_num / 100_000:.1f} Lakhs"
        else:
            rev_str_sum = f"₹{int(total_rev_num):,}"

        _set_admin_cache("influencers_full", {"items": items, "reach_str": reach_str, "rev_str_sum": rev_str_sum})

    filtered = items
    if platform and platform != "all":
        filtered = [x for x in filtered if x["platform"].lower() == platform.lower()]
    if status and status != "all":
        filtered = [x for x in filtered if x["status"].lower() == status.lower()]
    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            x for x in filtered
            if (
                q in x["name"].lower()
                or q in x["handle"].lower()
                or q in x["location"].lower()
                or q in x["category"].lower()
            )
        ]

    total = len(filtered)
    if page is not None or limit is not None:
        p = page or 1
        lim = limit or 9
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        paged_items = filtered[start : start + lim]
    else:
        safe_p = 1
        lim = total
        total_pages = 1
        paged_items = filtered

    return {
        "influencers": paged_items,
        "total": total,
        "page": safe_p,
        "limit": lim,
        "totalPages": total_pages,
        "summary": {
            "totalCreators": len(items),
            "activeCount": sum(1 for x in items if x["status"] == "Active"),
            "audienceReach": reach_str,
            "attributedRevenue": rev_str_sum,
        },
    }


@router.post("/influencers")
async def admin_create_influencer(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Creator name is required")

    now = datetime.now(timezone.utc)
    inf_id = f"inf-{uuid4().hex[:8]}"
    raw_handle = str(body.get("handle") or "creator").strip()
    handle = raw_handle if raw_handle.startswith("@") else f"@{raw_handle}"

    doc = {
        "id": inf_id,
        "fullName": name,
        "username": handle.lstrip("@"),
        "handle": handle,
        "platform": str(body.get("platform") or "Instagram"),
        "category": str(body.get("category") or "Local Business"),
        "followers": str(body.get("followers") or "150K"),
        "engagementRate": str(body.get("engagementRate") or "5.2%"),
        "location": str(body.get("location") or "India"),
        "status": str(body.get("status") or "Outreach"),
        "dealsClosed": 0,
        "revenueGenerated": "₹0",
        "email": str(body.get("contactEmail") or "creator@domain.com"),
        "phone": str(body.get("contactPhone") or "+91 98765 43210"),
        "created_at": now,
        "updated_at": now,
    }
    await db["influencer_profiles"].insert_one({**doc})
    await _create_admin_notification(
        db,
        title=f"New Creator Added: {name}",
        message=f"{handle} ({doc['platform']}) added to Creator Hub.",
        notif_type="info",
        category="Campaigns",
        action_url="/dashboard/influencers",
    )

    return {
        "success": True,
        "influencer": {
            "id": inf_id,
            "name": name,
            "handle": handle,
            "platform": doc["platform"],
            "category": doc["category"],
            "followers": doc["followers"],
            "engagementRate": doc["engagementRate"],
            "location": doc["location"],
            "status": doc["status"],
            "dealsClosed": 0,
            "revenueGenerated": "₹0",
            "contactEmail": doc["email"],
            "contactPhone": doc["phone"],
        },
    }


@router.patch("/influencers")
async def admin_update_influencer(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    inf_id = str(body.get("id") or "").strip()
    if not inf_id:
        raise HTTPException(status_code=400, detail="Influencer ID is required")

    update_fields: Dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
    if body.get("status") is not None:
        update_fields["status"] = str(body["status"])
    if body.get("name") is not None:
        update_fields["fullName"] = str(body["name"])

    query: Dict[str, Any] = {"id": inf_id}
    if ObjectId.is_valid(inf_id):
        query = {"$or": [{"id": inf_id}, {"_id": ObjectId(inf_id)}]}

    res = await db["influencer_profiles"].update_one(query, {"$set": update_fields})
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Influencer not found")
    return {"success": True}


# ---------------------------------------------------------------------------
# 13. Admin Leads & Inquiries CRM (GET / POST / PATCH / DELETE)
# ---------------------------------------------------------------------------

def _map_lead_doc(r: Dict[str, Any], idx: int = 0) -> Dict[str, Any]:
    dt_raw = r.get("created_at") or r.get("submittedAt")
    if isinstance(dt_raw, datetime):
        submitted_at = (dt_raw.replace(tzinfo=timezone.utc) if dt_raw.tzinfo is None else dt_raw).isoformat()
    elif isinstance(dt_raw, str) and dt_raw.strip():
        try:
            submitted_at = datetime.fromisoformat(dt_raw.replace("Z", "+00:00")).isoformat()
        except ValueError:
            submitted_at = datetime.now(timezone.utc).isoformat()
    else:
        submitted_at = datetime.now(timezone.utc).isoformat()

    raw_src = str(r.get("source") or "Website Landing").lower()
    if "whatsapp" in raw_src:
        src = "WhatsApp"
    elif "referral" in raw_src:
        src = "Direct Referral"
    elif "meta" in raw_src or "ad" in raw_src:
        src = "Meta Ads"
    else:
        src = "Website Landing"

    raw_status = str(r.get("status") or "new").lower()
    status_val = raw_status if raw_status in ("new", "contacted", "converted") else "new"
    notes_val = r.get("notes") or r.get("message") or r.get("subject") or "Inquired via SU AI Platform"

    return {
        "id": str(r.get("id") or r.get("_id") or f"lead-{idx + 1}"),
        "name": str(r.get("name") or r.get("fullName") or "Prospective Merchant"),
        "businessName": str(r.get("businessName") or r.get("business_name") or r.get("company") or r.get("subject") or "Retail Shop"),
        "phone": str(r.get("phone") or r.get("phone_number") or "+91 98765 00000"),
        "email": str(r.get("email") or "lead@example.com"),
        "source": src,
        "status": status_val,
        "notes": str(notes_val),
        "submittedAt": submitted_at,
    }


@router.get("/leads")
async def admin_get_leads(
    page: Optional[int] = Query(None, ge=1),
    limit: Optional[int] = Query(None, ge=1, le=200),
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    cached_leads = _get_admin_cache("leads_full")
    if cached_leads is not None:
        leads = cached_leads["leads"]
        summary = cached_leads["summary"]
    else:
        raw_leads = await db["leads"].find({}).sort("created_at", -1).to_list(length=500)
        leads = [_map_lead_doc(r, idx) for idx, r in enumerate(raw_leads)]
        summary = {
            "total": len(leads),
            "newLeads": sum(1 for l in leads if l["status"] == "new"),
            "contacted": sum(1 for l in leads if l["status"] == "contacted"),
            "demoScheduled": sum(1 for l in leads if l["status"] == "demo_scheduled"),
            "converted": sum(1 for l in leads if l["status"] == "converted"),
        }
        _set_admin_cache("leads_full", {"leads": leads, "summary": summary})

    filtered = leads
    if status and status != "all":
        filtered = [l for l in filtered if l["status"] == status]
    if source and source != "all":
        filtered = [l for l in filtered if l["source"] == source]
    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            l for l in filtered
            if (
                q in l["name"].lower()
                or q in l["businessName"].lower()
                or q in l["phone"].lower()
                or q in l["email"].lower()
                or q in str(l.get("notes") or "").lower()
            )
        ]

    total = len(filtered)
    if page is not None or limit is not None:
        p = page or 1
        lim = limit or 8
        total_pages = max(1, (total + lim - 1) // lim)
        safe_p = min(p, total_pages)
        start = (safe_p - 1) * lim
        paged_leads = filtered[start : start + lim]
    else:
        safe_p = 1
        lim = total
        total_pages = 1
        paged_leads = filtered

    return {
        "leads": paged_leads,
        "total": total,
        "page": safe_p,
        "limit": lim,
        "totalPages": total_pages,
        "backendConnected": True,
        "summary": summary,
    }


@router.post("/leads")
async def admin_create_lead(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    name = str(body.get("name") or "").strip()
    phone = str(body.get("phone") or "").strip()
    if not name or not phone:
        raise HTTPException(status_code=400, detail="Name and phone are required")

    now = datetime.now(timezone.utc)
    lead_id = f"lead-{uuid4().hex[:8]}"
    doc = {
        "id": lead_id,
        "name": name,
        "business_name": str(body.get("businessName") or "Local Enterprise").strip(),
        "phone": phone,
        "email": str(body.get("email") or "inquiry@dhandagrow.com").strip(),
        "source": str(body.get("source") or "Direct Referral"),
        "status": str(body.get("status") or "new"),
        "notes": str(body.get("notes") or "Direct inquiry submitted via admin CRM").strip(),
        "created_at": now,
        "updated_at": now,
    }
    await db["leads"].insert_one({**doc})
    await _create_admin_notification(
        db,
        title="New Business Lead Added",
        message=f"{name} ({doc['business_name']}) — Source: {doc['source']}.",
        notif_type="info",
        category="Leads",
        action_url="/dashboard/leads",
    )
    return {"success": True, "lead": _map_lead_doc(doc)}


@router.patch("/leads")
async def admin_update_lead(
    request: Request,
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    body = await request.json()
    lead_id = str(body.get("id") or "").strip()
    new_status = body.get("status")
    if not lead_id or not new_status:
        raise HTTPException(status_code=400, detail="ID and status required")

    update_fields: Dict[str, Any] = {
        "status": str(new_status),
        "updated_at": datetime.now(timezone.utc),
    }
    if body.get("notes") is not None:
        update_fields["notes"] = str(body["notes"])

    query: Dict[str, Any] = {"id": lead_id}
    if ObjectId.is_valid(lead_id):
        query = {"$or": [{"id": lead_id}, {"_id": ObjectId(lead_id)}]}

    res = await db["leads"].update_one(query, {"$set": update_fields})
    updated = await db["leads"].find_one(query)
    if res.matched_count == 0 or not updated:
        raise HTTPException(status_code=404, detail="Lead not found")

    mapped = _map_lead_doc(updated)
    await _create_admin_notification(
        db,
        title=f"Lead Status: {new_status}",
        message=f"{mapped['name']} ({mapped['businessName']}) moved to {new_status}.",
        notif_type="success" if str(new_status) == "converted" else "info",
        category="Leads",
        action_url="/dashboard/leads",
    )
    return {"success": True, "lead": mapped}


@router.delete("/leads")
async def admin_delete_lead(
    id: str = Query(...),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    query: Dict[str, Any] = {"id": id}
    if ObjectId.is_valid(id):
        query = {"$or": [{"id": id}, {"_id": ObjectId(id)}]}

    res = await db["leads"].delete_one(query)
    if res.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Lead not found")
    return {"success": True}











