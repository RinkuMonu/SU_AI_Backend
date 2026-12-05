"""Admin Suite endpoints (Users CRUD, Brand Kits, Notifications, Reports) for SU_AI_Backend."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from pymongo.errors import DuplicateKeyError

from app.core.database import get_database
from app.core.security import CurrentUser, require_admin

router = APIRouter()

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
async def admin_list_brand_kits(current_user: CurrentUser = Depends(require_admin)) -> Any:
    db = get_database()
    docs = await db["brand_kits"].find({}).sort([("updated_at", -1), ("created_at", -1)]).to_list(length=500)
    for d in docs:
        d["id"] = str(d.pop("_id"))
    return {"brandKits": docs, "total": len(docs)}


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
async def admin_get_notifications(current_user: CurrentUser = Depends(require_admin)) -> Any:
    db = get_database()
    docs = await db["admin_notifications"].find({}).sort("createdAt", -1).to_list(length=200)
    settings_doc = await db["admin_notification_settings"].find_one({"key": "default"})
    merged_settings = {**DEFAULT_NOTIFICATION_SETTINGS, **((settings_doc or {}).get("settings") or {})}

    items = []
    for d in docs:
        cat = d.get("category") or "System"
        if not _is_notification_category_enabled(cat, merged_settings):
            continue
        items.append(
            {
                "id": str(d.get("id") or d.get("_id")),
                "title": d.get("title"),
                "message": d.get("message"),
                "type": d.get("type") or "info",
                "category": cat,
                "timestamp": _format_relative_time(d.get("createdAt")) if d.get("createdAt") else (d.get("timestamp") or "Just now"),
                "read": bool(d.get("read")),
                "pinned": bool(d.get("pinned")),
                "actionUrl": d.get("actionUrl"),
            }
        )

    unread_count = sum(1 for n in items if not n["read"])
    return {"notifications": items, "settings": merged_settings, "unreadCount": unread_count}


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
        p = str(u.get("plan") or u.get("subscription_plan") or "Free").strip() or "Free"
        plan_counts[p] = plan_counts.get(p, 0) + 1
        if u.get("status") != "suspended" and u.get("is_active") is not False and p.lower() != "free":
            active_subs += 1

    top_plans = sorted(
        [
            {
                "title": f"{p} Plan",
                "revenue": f"₹{(cnt * PLAN_MONTHLY_PRICING.get(p, 0)):,}",
                "growth": "+22.4%" if "business" in p.lower() else "+14.8%",
                "users": f"{cnt:,} subscribers",
                "rawRev": cnt * PLAN_MONTHLY_PRICING.get(p, 0),
            }
            for p, cnt in plan_counts.items()
        ],
        key=lambda x: x["rawRev"],
        reverse=True,
    )[:4]

    txs = await db["transactions"].find({}).to_list(length=2000)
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

    paid_in_range = [
        t for t in txs
        if str(t.get("status") or "paid").lower() == "paid"
        and (dt := _parse_dt(t.get("created_at") or t.get("date"))) is not None
        and start <= dt <= end
    ]
    total_revenue = sum(int(t.get("amount") or 0) for t in paid_in_range)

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
    for idx in range(bucket_count):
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
            "usersTrend": "↑ 12.5%",
            "totalRevenue": f"₹{total_revenue:,}",
            "revenueTrend": "↑ 18.2%",
            "activeSubscriptions": f"{active_subs:,}",
            "subsTrend": "↑ 10.1%",
            "monthlyRevenue": f"₹{total_revenue:,}",
            "mrrTrend": "↑ 8.4%",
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
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    db = get_database()
    now = datetime.now(timezone.utc)
    raw_txs = await db["payment_transactions"].find({}).sort("created_at", -1).to_list(length=2000)
    users_docs = await db["users"].find({}, {"email": 1, "name": 1, "full_name": 1, "business_name": 1, "plan": 1, "subscription_plan": 1, "avatar": 1}).to_list(length=5000)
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

        row = {
            "id": str(t.get("id") or t.get("_id") or f"TXN-{idx + 1}"),
            "orderId": order_id,
            "cfPaymentId": cf_payment_id,
            "timestamp": dt.strftime("%d %b %Y, %I:%M %p"),
            "merchantName": merchant_name,
            "merchantEmail": merchant_email,
            "businessName": business_name,
            "businessTier": _tier_from_plan(plan_or_item),
            "avatar": str(user_doc.get("avatar") or f"https://ui-avatars.com/api/?name={merchant_name.replace(' ', '+')}&background=7d36fa&color=fff"),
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

    return {"transactions": items, "total": len(items)}


