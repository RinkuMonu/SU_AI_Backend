"""Authoritative backend service for the DhandaGrow AI Influencer Dashboard.

All dashboard overview statistics, profile completion/scoring, recommended
businesses, saved businesses, recent activity feeds, and user notifications
are computed strictly from real MongoDB records with zero fabricated data.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from bson import ObjectId
from fastapi import HTTPException, status
from pymongo.errors import DuplicateKeyError

from app.core.database import get_database
from app.services.chat_service import ChatService

logger = logging.getLogger(__name__)

# ── Business Category Normalization ──────────────────────────────────────────

STANDARD_BUSINESS_CATEGORIES: List[str] = [
    "Cafés and Restaurants",
    "Fashion and Boutiques",
    "Beauty and Salons",
    "Fitness and Gyms",
    "Local Shops",
    "Travel and Hospitality",
    "Tech & Electronics",
    "Education & Coaching",
    "Events & Entertainment",
    "Health & Wellness",
]

CATEGORY_ALIASES: Dict[str, List[str]] = {
    "Cafés and Restaurants": [
        "cafés and restaurants",
        "cafes and restaurants",
        "cafes & restaurants",
        "cafés & restaurants",
        "cafe",
        "cafes",
        "coffee",
        "restaurant",
        "restaurants",
        "food",
        "food & beverage",
        "food and beverage",
        "f&b",
        "bakery",
        "dining",
        "eatery",
    ],
    "Fashion and Boutiques": [
        "fashion and boutiques",
        "fashion & boutiques",
        "fashion & lifestyle",
        "fashion & apparel",
        "fashion",
        "boutique",
        "boutiques",
        "apparel",
        "clothing",
        "garments",
        "lifestyle",
        "jewelry",
        "jewellery",
        "accessories",
        "footwear",
    ],
    "Beauty and Salons": [
        "beauty and salons",
        "beauty & salons",
        "beauty & personal care",
        "beauty & wellness",
        "beauty",
        "salon",
        "salons",
        "parlour",
        "parlor",
        "skincare",
        "cosmetics",
        "makeup",
        "grooming",
        "spa",
    ],
    "Fitness and Gyms": [
        "fitness and gyms",
        "fitness & gyms",
        "fitness",
        "gym",
        "gyms",
        "yoga",
        "pilates",
        "crossfit",
        "sports",
        "athletic",
        "workout",
    ],
    "Local Shops": [
        "local shops",
        "local_shops",
        "local shop",
        "local business",
        "local store",
        "shop",
        "shops",
        "store",
        "stores",
        "retail",
        "grocery",
        "supermarket",
        "kirana",
        "home & decor",
        "home decor",
        "handicraft",
        "gift shop",
    ],
    "Travel and Hospitality": [
        "travel and hospitality",
        "travel & hospitality",
        "travel",
        "hospitality",
        "hotel",
        "hotels",
        "resort",
        "resorts",
        "homestay",
        "tourism",
        "staycation",
    ],
    "Tech & Electronics": [
        "tech & electronics",
        "tech",
        "technology",
        "software",
        "saas",
        "ai",
        "electronics",
        "gadget",
        "gadgets",
        "it",
    ],
    "Education & Coaching": [
        "education & coaching",
        "education",
        "coaching",
        "edtech",
        "academy",
        "training",
        "institute",
    ],
    "Events & Entertainment": [
        "events & entertainment",
        "events",
        "event",
        "entertainment",
        "media",
        "photography",
        "wedding",
        "music",
    ],
    "Health & Wellness": [
        "health & wellness",
        "health",
        "healthcare",
        "clinic",
        "wellness",
        "nutrition",
        "ayurveda",
        "dental",
    ],
}

# ── Status Constants ─────────────────────────────────────────────────────────

ACTIVE_COLLABORATION_STATUSES: Set[str] = {
    "active",
    "in_progress",
    "accepted",
    "approved",
    "hired",
    "ongoing",
    "content_pending",
    "submitted",
    "content_submitted",
    "under_review",
    "revision_requested",
    "changes_requested",
}

COMPLETED_COLLABORATION_STATUSES: Set[str] = {
    "completed",
    "done",
    "finished",
    "settled",
    "paid",
}

INACTIVE_EXCLUDED_STATUSES: Set[str] = {
    "pending",
    "requested",
    "applied",
    "invited",
    "pending_influencer_response",
    "pending_business_approval",
    "payment_pending",
    "declined",
    "rejected",
    "cancelled",
    "canceled",
    "expired",
    "withdrawn",
    "failed",
}

AWAITING_INFLUENCER_RESPONSE_STATUSES: Set[str] = {
    "pending_influencer_response",
    "invited",
    "requested",
    "offer_sent",
    "awaiting_influencer",
    "business_invited",
}

VERIFIED_PAID_EARNING_STATUSES: Set[str] = {
    "paid",
    "completed",
    "settled",
    "credited",
    "disbursed",
    "verified",
}

EXCLUDED_EARNING_STATUSES: Set[str] = {
    "pending",
    "processing",
    "failed",
    "cancelled",
    "canceled",
    "rejected",
    "declined",
    "refunded",
}

PRIVATE_BUSINESS_FIELDS: Set[str] = {
    "owner_id",
    "user_id",
    "created_by",
    "email",
    "contact_email",
    "owner_email",
    "phone",
    "contact_phone",
    "owner_phone",
    "mobile",
    "pan",
    "gst",
    "gst_number",
    "registration_number",
    "bank_details",
    "upi_id",
    "payout_account",
    "internal_notes",
    "admin_notes",
    "password_hash",
    "secret",
}

PLACEHOLDER_BUSINESS_NAMES: Set[str] = {
    "",
    "my business",
    "test business",
    "test brand",
    "sample business",
    "demo business",
    "untitled",
    "untitled business",
}


# ── Pure Helpers ─────────────────────────────────────────────────────────────

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return utc_now().isoformat().replace("+00:00", "Z")


def to_sort_ts(value: Any) -> float:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    if isinstance(value, str) and value.strip():
        try:
            normalized = value.strip().replace("Z", "+00:00")
            return datetime.fromisoformat(normalized).timestamp()
        except Exception:
            return 0.0
    return 0.0


def safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = re.sub(r"[^\d.\-]", "", value)
        if not cleaned:
            return default
        try:
            return float(cleaned)
        except ValueError:
            return default
    return default


def sanitize_text(value: Optional[str], max_len: int = 1000) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value).strip()
    if max_len and len(cleaned) > max_len:
        cleaned = cleaned[:max_len].strip()
    return cleaned


def sanitize_string_list(values: Any, max_items: int = 15, max_item_len: int = 80) -> List[str]:
    if not isinstance(values, list):
        return []
    result: List[str] = []
    seen: Set[str] = set()
    for raw in values:
        item = sanitize_text(str(raw) if raw is not None else "", max_len=max_item_len)
        if item and item.lower() not in seen:
            seen.add(item.lower())
            result.append(item)
            if len(result) >= max_items:
                break
    return result


def validate_object_id(raw_id: str, label: str = "ID") -> ObjectId:
    if not raw_id or not ObjectId.is_valid(str(raw_id).strip()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label} format",
        )
    return ObjectId(str(raw_id).strip())


def normalize_business_category(raw_cat: Optional[str]) -> str:
    val = (raw_cat or "").strip()
    if not val:
        return "Local Shops"
    low = val.lower()
    for canonical, aliases in CATEGORY_ALIASES.items():
        if low == canonical.lower() or low in aliases:
            return canonical
    for canonical, aliases in CATEGORY_ALIASES.items():
        if any(alias in low for alias in aliases if len(alias) >= 4):
            return canonical
    return val


def category_match_terms(raw_cat: Optional[str]) -> Set[str]:
    val = (raw_cat or "").strip()
    if not val or val.lower() in {"all", "all categories", "recommended", "explore"}:
        return set()
    canonical = normalize_business_category(val)
    terms: Set[str] = {val.lower(), canonical.lower()}
    for alias in CATEGORY_ALIASES.get(canonical, []):
        terms.add(alias.lower())
    return terms


def _id_candidates(user_id: str, profile_doc: Optional[Dict[str, Any]] = None) -> List[Any]:
    candidates: List[Any] = []
    seen: Set[str] = set()

    def _add(val: Any) -> None:
        if val is None:
            return
        s = str(val).strip()
        if not s or s in seen:
            return
        seen.add(s)
        candidates.append(s)
        if ObjectId.is_valid(s):
            candidates.append(ObjectId(s))

    _add(user_id)
    if profile_doc:
        _add(profile_doc.get("_id"))
        _add(profile_doc.get("user_id"))
    return candidates


def calculate_profile_completion_details(
    profile_doc: Optional[Dict[str, Any]],
    user_doc: Optional[Dict[str, Any]] = None,
    social_connections: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Compute a consistent 0-100 profile completion percentage across 8 core fields."""
    doc = profile_doc or {}
    usr = user_doc or {}
    conns = social_connections or []

    profile_image = (
        doc.get("profile_image")
        or doc.get("avatar")
        or usr.get("profile_image")
        or usr.get("avatar")
        or ""
    )
    creator_name = doc.get("full_name") or doc.get("name") or usr.get("name") or ""
    username = doc.get("username") or ""
    bio = doc.get("bio") or ""
    location = doc.get("location") or doc.get("city") or ""

    niches_raw = doc.get("niches") if isinstance(doc.get("niches"), list) else []
    primary_niche = (doc.get("primary_niche") or doc.get("category") or "").strip()
    has_niches = bool([n for n in niches_raw if str(n).strip()]) or bool(primary_niche)

    portfolio = doc.get("portfolio") if isinstance(doc.get("portfolio"), list) else []
    has_portfolio = len(portfolio) > 0

    has_connected_social = any(
        bool(c.get("connected"))
        or str(c.get("status", "")).strip().lower() in {"connected", "verified"}
        or str(c.get("verification_status", "")).strip().upper() == "VERIFIED"
        for c in conns
    )
    if not has_connected_social and isinstance(doc.get("social_accounts"), dict):
        for acc in doc["social_accounts"].values():
            if isinstance(acc, dict) and (
                (acc.get("connected") is True and str(acc.get("verification_method", "")).lower() == "oauth")
                or str(acc.get("verification_status", "")).upper() == "VERIFIED"
            ):
                has_connected_social = True
                break

    breakdown: Dict[str, bool] = {
        "profile_image": bool(str(profile_image).strip()),
        "creator_name": bool(str(creator_name).strip()),
        "username": bool(str(username).strip()),
        "bio": bool(str(bio).strip()),
        "location": bool(str(location).strip()),
        "selected_niches": has_niches,
        "portfolio": has_portfolio,
        "social_account_connection_status": has_connected_social,
    }

    completed_fields = [k for k, v in breakdown.items() if v]
    missing_fields = [k for k, v in breakdown.items() if not v]
    percentage = int(round((len(completed_fields) / len(breakdown)) * 100))

    return {
        "completion_percentage": percentage,
        "profile_completion": percentage,
        "completed_fields": completed_fields,
        "missing_fields": missing_fields,
        "breakdown": breakdown,
    }


def calculate_profile_score(
    completion_percentage: int,
    verification_status: str,
    portfolio_count: int = 0,
    completed_collaborations: int = 0,
) -> int:
    """Compute a deterministic 0-100 quality score strictly from real profile data."""
    comp_points = round(max(0, min(100, completion_percentage)) * 0.60)
    ver_upper = (verification_status or "UNVERIFIED").upper()
    if ver_upper == "VERIFIED":
        ver_points = 20
    elif ver_upper == "PENDING":
        ver_points = 10
    else:
        ver_points = 0
    portfolio_points = min(max(0, int(portfolio_count)), 5) * 2
    collab_points = min(max(0, int(completed_collaborations)), 5) * 2
    return max(0, min(100, int(comp_points + ver_points + portfolio_points + collab_points)))


# ── Service Class ────────────────────────────────────────────────────────────

class InfluencerDashboardService:
    """DB-backed business logic for the Influencer Dashboard & supporting APIs."""

    @staticmethod
    def _db(db: Any = None):
        return db if db is not None else get_database()

    # ── Verification & Social Status ─────────────────────────────────────────

    @classmethod
    async def get_verification_and_social_status(
        cls,
        user_id: str,
        profile_doc: Optional[Dict[str, Any]] = None,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        conns = await database["influencer_social_connections"].find(
            {"user_id": user_id}
        ).to_list(length=20)

        connected_platforms: List[str] = []
        pending_found = False
        social_accounts: Dict[str, Any] = {}

        if profile_doc and isinstance(profile_doc.get("social_accounts"), dict):
            for plat, val in profile_doc["social_accounts"].items():
                if isinstance(val, dict):
                    social_accounts[plat] = {
                        k: v
                        for k, v in val.items()
                        if k not in {"access_token", "refresh_token", "token_secret"}
                    }

        for conn in conns:
            plat = str(conn.get("platform") or "").strip().lower()
            if not plat:
                continue
            status_low = str(conn.get("status", "")).strip().lower()
            conn_ver = str(conn.get("verification_status", "")).strip().upper()
            is_conn = bool(conn.get("connected")) or status_low in {"connected", "verified"}
            if conn_ver == "VERIFIED" or status_low == "verified" or bool(conn.get("connected") and status_low != "pending"):
                if plat not in connected_platforms:
                    connected_platforms.append(plat)
                social_accounts[plat] = {
                    **(social_accounts.get(plat, {}) if isinstance(social_accounts.get(plat), dict) else {}),
                    "connected": True,
                    "verification_status": "VERIFIED",
                    "platform_account_id": conn.get("platform_account_id"),
                    "username": conn.get("username") or conn.get("platform_username") or social_accounts.get(plat, {}).get("username", ""),
                }
            elif conn_ver == "PENDING" or status_low == "pending":
                pending_found = True

        if connected_platforms:
            verification_status = "VERIFIED"
            is_social_verified = True
        elif pending_found:
            verification_status = "PENDING"
            is_social_verified = False
        else:
            verification_status = "UNVERIFIED"
            is_social_verified = False

        return {
            "verification_status": verification_status,
            "is_social_verified": is_social_verified,
            "connected_platforms": connected_platforms,
            "social_accounts": social_accounts,
            "raw_connections": conns,
        }

    # ── Statistics & Overview Metrics ────────────────────────────────────────

    @classmethod
    async def compute_statistics(
        cls,
        user_id: str,
        profile_doc: Optional[Dict[str, Any]] = None,
        completion_percentage: int = 0,
        verification_status: str = "UNVERIFIED",
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        candidates = _id_candidates(user_id, profile_doc)
        cand_strs = {str(c) for c in candidates}

        collabs, hiring_reqs, applications, earnings_docs, payout_docs, available_campaigns = await asyncio.gather(
            database["collaborations"].find(
                {"influencer_id": {"$in": candidates}},
                {"status": 1, "hiring_request_id": 1, "business_id": 1, "campaign_id": 1, "title": 1, "brand_name": 1, "payout_amount": 1, "agreed_price": 1, "amount": 1, "agreed_amount": 1, "budget": 1, "payment_status": 1, "deadline": 1, "updated_at": 1, "created_at": 1},
            ).sort("updated_at", -1).to_list(length=200),
            database["hiring_requests"].find(
                {
                    "$or": [
                        {"influencer_user_id": {"$in": candidates}},
                        {"influencer_id": {"$in": candidates}},
                    ]
                },
                {"status": 1, "business_id": 1, "campaign_id": 1, "title": 1, "campaign_title": 1, "business_name": 1, "brand_name": 1, "agreed_amount": 1, "agreed_price": 1, "budget": 1, "updated_at": 1, "created_at": 1},
            ).sort("updated_at", -1).to_list(length=200),
            database["campaign_applications"].find(
                {"influencer_id": {"$in": candidates}},
                {"status": 1, "business_id": 1, "campaign_id": 1},
            ).sort("updated_at", -1).to_list(length=200),
            database["influencer_earnings"].find(
                {"influencer_id": {"$in": candidates}},
                {"status": 1, "amount": 1, "net_amount": 1, "payout_amount": 1, "collaboration_id": 1},
            ).to_list(length=200),
            database["marketplace_payouts"].find(
                {
                    "$or": [
                        {"influencer_user_id": {"$in": candidates}},
                        {"influencer_id": {"$in": candidates}},
                    ]
                },
                {"status": 1, "payout_status": 1, "amount": 1, "net_amount": 1, "payout_amount": 1, "collaboration_id": 1, "hiring_request_id": 1},
            ).to_list(length=200),
            database["influencer_campaigns"].count_documents(
                {"status": {"$in": ["active", "open", "published"]}}
            ),
        )

        # 1. Deduplicated Active & Completed Collaborations
        active_collab_keys: Set[str] = set()
        completed_collab_keys: Set[str] = set()
        active_collab_docs: List[Dict[str, Any]] = []
        completed_collab_docs: List[Dict[str, Any]] = []
        linked_hiring_req_ids: Set[str] = set()
        collab_campaign_pairs: Set[Tuple[str, str]] = set()

        for c in collabs:
            cid = str(c.get("_id"))
            status_val = str(c.get("status") or "").strip().lower()
            if c.get("hiring_request_id"):
                linked_hiring_req_ids.add(str(c["hiring_request_id"]))
            biz_key = str(c.get("business_id") or "")
            camp_key = str(c.get("campaign_id") or "")
            if biz_key or camp_key:
                collab_campaign_pairs.add((biz_key, camp_key))

            if status_val in ACTIVE_COLLABORATION_STATUSES:
                if cid not in active_collab_keys:
                    active_collab_keys.add(cid)
                    active_collab_docs.append(c)
            elif status_val in COMPLETED_COLLABORATION_STATUSES:
                if cid not in completed_collab_keys:
                    completed_collab_keys.add(cid)
                    completed_collab_docs.append(c)

        for hr in hiring_reqs:
            hr_id = str(hr.get("_id"))
            if hr_id in linked_hiring_req_ids:
                continue
            status_val = str(hr.get("status") or "").strip().lower()
            if status_val in ACTIVE_COLLABORATION_STATUSES:
                key = f"hr:{hr_id}"
                if key not in active_collab_keys:
                    active_collab_keys.add(key)
                    active_collab_docs.append(
                        {
                            "_id": hr.get("_id"),
                            "business_id": hr.get("business_id"),
                            "campaign_id": hr.get("campaign_id"),
                            "title": hr.get("title") or hr.get("campaign_title") or "Brand Collaboration",
                            "brand_name": hr.get("business_name") or hr.get("brand_name") or "Brand Partner",
                            "status": status_val,
                            "payout_amount": hr.get("agreed_amount") or hr.get("agreed_price") or hr.get("budget") or 0,
                            "updated_at": hr.get("updated_at") or hr.get("created_at"),
                            "created_at": hr.get("created_at"),
                        }
                    )
            elif status_val in COMPLETED_COLLABORATION_STATUSES:
                key = f"hr:{hr_id}"
                if key not in completed_collab_keys:
                    completed_collab_keys.add(key)
                    completed_collab_docs.append(hr)

        # 2. Deduplicated Collaboration Requests awaiting influencer response
        request_keys: Set[str] = set()
        for hr in hiring_reqs:
            hr_id = str(hr.get("_id"))
            if hr_id in linked_hiring_req_ids:
                continue
            status_val = str(hr.get("status") or "").strip().lower()
            doc_dir = str(
                hr.get("direction")
                or ("INFLUENCER_TO_BUSINESS" if str(hr.get("initiated_by") or "").lower() == "influencer" else "BUSINESS_TO_INFLUENCER")
            ).upper()
            default_awaiting = "business" if doc_dir == "INFLUENCER_TO_BUSINESS" else "influencer"
            awaiting_side = str(hr.get("awaiting_response_from") or default_awaiting).strip().lower()
            is_incoming_pending = status_val == "pending" and doc_dir == "BUSINESS_TO_INFLUENCER"
            is_other_awaiting = status_val in (AWAITING_INFLUENCER_RESPONSE_STATUSES - {"pending"})
            is_incoming_neg = status_val == "negotiation" and awaiting_side == "influencer"
            if is_incoming_pending or is_other_awaiting or is_incoming_neg:
                dedupe = f"hr:{hr_id}"
                request_keys.add(dedupe)

        for app in applications:
            app_id = str(app.get("_id"))
            status_val = str(app.get("status") or "").strip().lower()
            if status_val in AWAITING_INFLUENCER_RESPONSE_STATUSES:
                biz_key = str(app.get("business_id") or "")
                camp_key = str(app.get("campaign_id") or "")
                if (biz_key, camp_key) in collab_campaign_pairs and (biz_key or camp_key):
                    continue
                dedupe = f"camp:{camp_key}:{biz_key}" if camp_key else f"app:{app_id}"
                request_keys.add(dedupe)

        # 3. Total Verified/Completed Earnings (exclude pending, failed, cancelled)
        total_earnings = 0.0
        pending_payouts = 0.0
        paid_collab_ids: Set[str] = set()
        seen_earning_keys: Set[str] = set()

        for ed in earnings_docs:
            eid = str(ed.get("_id"))
            st = str(ed.get("status") or "").strip().lower()
            amt = safe_float(ed.get("amount") or ed.get("net_amount") or ed.get("payout_amount"), 0.0)
            if ed.get("collaboration_id"):
                paid_collab_ids.add(str(ed["collaboration_id"]))
            if st in VERIFIED_PAID_EARNING_STATUSES and amt > 0:
                if eid not in seen_earning_keys:
                    seen_earning_keys.add(eid)
                    total_earnings += amt
            elif st in {"pending", "approved", "processing"} and amt > 0:
                pending_payouts += amt

        for pd in payout_docs:
            pid = str(pd.get("_id"))
            st = str(pd.get("status") or pd.get("payout_status") or "").strip().lower()
            amt = safe_float(pd.get("amount") or pd.get("net_amount") or pd.get("payout_amount"), 0.0)
            if pd.get("collaboration_id"):
                paid_collab_ids.add(str(pd["collaboration_id"]))
            key = f"payout:{pid}"
            if st in VERIFIED_PAID_EARNING_STATUSES and amt > 0:
                if key not in seen_earning_keys:
                    seen_earning_keys.add(key)
                    total_earnings += amt
            elif st in {"pending", "processing"} and amt > 0:
                pending_payouts += amt

        for col in collabs:
            cid = str(col.get("_id"))
            if cid in paid_collab_ids:
                continue
            st = str(col.get("status") or "").strip().lower()
            pay_st = str(col.get("payment_status") or "").strip().lower()
            amt = safe_float(
                col.get("payout_amount")
                or col.get("agreed_price")
                or col.get("amount")
                or col.get("agreed_amount")
                or col.get("budget"),
                0.0,
            )
            if amt <= 0:
                continue
            if pay_st in EXCLUDED_EARNING_STATUSES or st in EXCLUDED_EARNING_STATUSES:
                if st in ACTIVE_COLLABORATION_STATUSES or pay_st == "pending":
                    pending_payouts += amt
                continue
            if st in COMPLETED_COLLABORATION_STATUSES or pay_st in VERIFIED_PAID_EARNING_STATUSES:
                total_earnings += amt
                paid_collab_ids.add(cid)
            elif st in ACTIVE_COLLABORATION_STATUSES:
                pending_payouts += amt

        # Count available open campaigns (computed above concurrently)
        applied_campaign_ids = {
            str(a.get("campaign_id")) for a in applications if a.get("campaign_id")
        }
        portfolio_count = len(profile_doc.get("portfolio", [])) if profile_doc and isinstance(profile_doc.get("portfolio"), list) else 0
        profile_score = calculate_profile_score(
            completion_percentage=completion_percentage,
            verification_status=verification_status,
            portfolio_count=portfolio_count,
            completed_collaborations=len(completed_collab_keys),
        )

        return {
            "active_collaborations": len(active_collab_keys),
            "completed_collaborations": len(completed_collab_keys),
            "collaboration_requests": len(request_keys),
            "total_earnings": round(total_earnings, 2),
            "pending_payouts": round(pending_payouts, 2),
            "profile_score": profile_score,
            "available_opportunities": int(available_campaigns),
            "active_collab_docs": active_collab_docs,
            "applied_campaign_ids": applied_campaign_ids,
            "applications": applications,
            "hiring_reqs": hiring_reqs,
            "raw_collabs": collabs,
            "candidate_strings": cand_strs,
        }

    # ── Recommended Businesses ───────────────────────────────────────────────

    @staticmethod
    def _sanitize_business_card(
        biz: Dict[str, Any],
        kit: Optional[Dict[str, Any]],
        saved_ids: Set[str],
        creator_niches: List[str],
    ) -> Optional[Dict[str, Any]]:
        biz_id = str(biz.get("_id"))
        name_candidates = [
            (kit.get("business_name") if kit else None),
            biz.get("business_name"),
            biz.get("name"),
        ]
        raw_name = ""
        for cand in name_candidates:
            s = str(cand or "").strip()
            if s and s.lower() not in PLACEHOLDER_BUSINESS_NAMES:
                raw_name = s
                break
        if not raw_name:
            return None

        category_raw = (
            (kit.get("business_category") if kit else None)
            or biz.get("category")
            or biz.get("industry")
            or biz.get("business_category")
            or ""
        ).strip()
        description = (
            (kit.get("business_description") if kit else None)
            or biz.get("description")
            or ""
        ).strip()
        tagline = (
            (kit.get("tagline") if kit else None)
            or biz.get("tagline")
            or ""
        ).strip()
        logo_url = (
            (kit.get("logo_url") if kit else None)
            or biz.get("logo_url")
            or biz.get("logo")
            or None
        )
        location = (
            biz.get("location")
            or biz.get("city")
            or (kit.get("city") if kit else None)
            or biz.get("address")
            or ""
        ).strip()
        website_url = (
            biz.get("website")
            or biz.get("website_url")
            or (kit.get("website_url") if kit else None)
            or None
        )

        # Skip empty dummy/stub entries with no real public presence
        if not (category_raw or description or logo_url or tagline or location):
            return None

        # Public social links only (never expose OAuth tokens or secrets)
        social_links: Dict[str, str] = {}
        ig_val = biz.get("instagram") or (kit.get("instagram") if kit else None) or biz.get("instagram_username")
        if ig_val and isinstance(ig_val, str) and ig_val.strip():
            social_links["instagram"] = ig_val.strip()
        fb_val = biz.get("facebook_page_name") or biz.get("facebook_url")
        if fb_val and isinstance(fb_val, str) and fb_val.strip():
            social_links["facebook"] = fb_val.strip()
        li_val = biz.get("linkedin_url")
        if li_val and isinstance(li_val, str) and li_val.strip():
            social_links["linkedin"] = li_val.strip()

        is_verified = bool(biz.get("is_verified") or biz.get("verified"))
        ver_status = str(biz.get("verification_status") or ("VERIFIED" if is_verified else "UNVERIFIED")).upper()
        if ver_status not in {"VERIFIED", "UNVERIFIED", "PENDING_REVIEW", "REJECTED"}:
            ver_status = "VERIFIED" if is_verified else "UNVERIFIED"

        # Completion percentage from kit or public fields
        kit_pct = kit.get("completion_percentage") if kit else None
        if isinstance(kit_pct, (int, float)) and kit_pct > 0:
            completion_pct = int(round(min(100, max(0, float(kit_pct)))))
        else:
            checks = [
                bool(raw_name),
                bool(category_raw),
                bool(description),
                bool(location),
                bool(logo_url),
                bool(website_url or social_links),
            ]
            completion_pct = int(round((sum(1 for c in checks if c) / len(checks)) * 100))
        comp_status = "COMPLETE" if (
            completion_pct >= 80
            or biz.get("brand_kit_completed") is True
            or biz.get("onboarding_completed") is True
            or (kit and kit.get("brand_kit_completed") is True)
        ) else "PARTIAL"

        canonical_category = normalize_business_category(category_raw)
        match_score = 50
        match_reasons: List[str] = []
        if creator_niches:
            lower_niches = {n.lower() for n in creator_niches}
            cat_terms = category_match_terms(canonical_category)
            if canonical_category.lower() in lower_niches or (lower_niches & cat_terms):
                match_score = 92
                match_reasons.append(f"Niche & category match: {canonical_category}")
            elif any(n in description.lower() or n in category_raw.lower() for n in lower_niches if len(n) >= 3):
                match_score = 80
                match_reasons.append(f"Related to your creator niche ({canonical_category})")
        if bool(biz.get("is_verified") or biz.get("verified")):
            match_reasons.append("Verified business account")
        if logo_url:
            match_score = min(100, match_score + 4)
        if description:
            match_score = min(100, match_score + 4)
            match_reasons.append("Complete brand profile & story")
        if not match_reasons:
            match_reasons.append(f"Active {canonical_category} partner")

        card = {
            "id": biz_id,
            "business_id": biz_id,
            "business_name": raw_name,
            "category": canonical_category,
            "raw_category": category_raw or canonical_category,
            "location": location or "India",
            "description": description,
            "tagline": tagline,
            "logo_url": logo_url,
            "website_url": website_url,
            "social_links": social_links,
            "is_saved": biz_id in saved_ids,
            "is_verified": ver_status == "VERIFIED",
            "verification_status": ver_status,
            "completion_percentage": completion_pct,
            "profile_completion_status": comp_status,
            "match_score": match_score,
            "match_percentage": match_score,
            "match_reasons": match_reasons,
            "created_at": to_iso(biz.get("created_at")) if biz.get("created_at") else None,
        }
        for priv in PRIVATE_BUSINESS_FIELDS:
            card.pop(priv, None)
        return card

    @staticmethod
    def _is_business_eligible(
        biz: Dict[str, Any],
        kit: Optional[Dict[str, Any]],
        owner_user: Optional[Dict[str, Any]],
    ) -> bool:
        """Enforce business onboarding completion, account activity, and moderation rules."""
        if biz.get("is_deleted") is True or biz.get("is_public") is False:
            return False
        if str(biz.get("visibility") or "").lower() in {"private", "hidden", "deleted"}:
            return False
        if str(biz.get("status") or "").lower() in {"deleted", "suspended", "inactive", "banned", "archived"}:
            return False
        if str(biz.get("moderation_status") or "").lower() in {"suspended", "banned", "rejected", "flagged"}:
            return False

        if owner_user:
            if owner_user.get("is_active") is False or owner_user.get("is_suspended") is True or owner_user.get("is_banned") is True:
                return False
            if str(owner_user.get("status") or "").lower() in {"suspended", "banned", "deleted", "inactive"}:
                return False

        if biz.get("onboarding_completed") is False:
            return False

        owner_completed = bool(
            owner_user and (
                owner_user.get("onboardingCompleted") is True
                or owner_user.get("onboarding_completed") is True
                or str(owner_user.get("onboarding_status") or "").lower() == "completed"
                or owner_user.get("onboarding_completed_at")
            )
        )
        biz_completed = bool(
            biz.get("brand_kit_completed") is True
            or biz.get("onboarding_completed") is True
            or biz.get("plan_activation_completed") is True
            or biz.get("social_connectivity_completed") is True
            or str(biz.get("onboarding_status") or "").lower() == "completed"
        )
        kit_completed = bool(
            kit and (
                kit.get("brand_kit_completed") is True
                or str(kit.get("brand_kit_status") or "").lower() == "completed"
            )
        )
        return owner_completed or biz_completed or kit_completed

    @classmethod
    async def list_recommended_businesses(
        cls,
        user_id: str,
        category: Optional[str] = None,
        search: Optional[str] = None,
        location: Optional[str] = None,
        page: int = 1,
        limit: int = 12,
        creator_niches: Optional[List[str]] = None,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        page = max(1, int(page))
        limit = max(1, min(50, int(limit)))

        biz_query: Dict[str, Any] = {
            "is_deleted": {"$ne": True},
            "is_public": {"$ne": False},
            "visibility": {"$nin": ["private", "hidden", "deleted"]},
            "status": {"$nin": ["deleted", "suspended", "inactive", "banned", "archived"]},
        }
        biz_proj = {
            "_id": 1, "business_name": 1, "name": 1, "category": 1, "industry": 1, "business_category": 1,
            "business_type": 1, "location": 1, "city": 1, "state": 1, "country": 1, "address": 1,
            "description": 1, "tagline": 1, "logo_url": 1, "logo": 1, "website": 1,
            "website_url": 1, "social_links": 1, "instagram": 1, "instagram_username": 1,
            "facebook_page_name": 1, "facebook_url": 1, "linkedin_url": 1,
            "is_verified": 1, "verified": 1, "verification_status": 1,
            "owner_id": 1, "ownerId": 1, "user_id": 1, "userId": 1,
            "onboardingCompleted": 1, "onboarding_completed": 1, "brand_kit_completed": 1,
            "plan_activation_completed": 1, "social_connectivity_completed": 1, "onboarding_status": 1,
            "business_profile_completed": 1, "created_at": 1, "is_deleted": 1, "is_public": 1,
            "visibility": 1, "status": 1, "moderation_status": 1,
        }
        saved_docs, biz_docs = await asyncio.gather(
            database["influencer_saved_businesses"].find(
                {"influencer_id": user_id}, {"business_id": 1}
            ).to_list(length=200),
            database["businesses"].find(biz_query, biz_proj).sort("created_at", -1).to_list(length=250),
        )
        saved_ids = {str(s["business_id"]) for s in saved_docs if s.get("business_id")}
        if not biz_docs:
            return {
                "businesses": [],
                "total": 0,
                "page": page,
                "limit": limit,
                "has_more": False,
                "categories": STANDARD_BUSINESS_CATEGORIES,
            }

        biz_id_strs = [str(b["_id"]) for b in biz_docs]
        owner_str_list = list({
            str(b.get("owner_id") or b.get("ownerId") or b.get("user_id") or b.get("userId") or "")
            for b in biz_docs
            if (b.get("owner_id") or b.get("ownerId") or b.get("user_id") or b.get("userId"))
        })
        owner_oids: List[ObjectId] = [ObjectId(o) for o in owner_str_list if ObjectId.is_valid(o)]

        async def _fetch_owners():
            if not owner_oids:
                return []
            return await database["users"].find(
                {"_id": {"$in": owner_oids}},
                {"_id": 1, "onboardingCompleted": 1, "onboarding_completed": 1, "brand_kit_completed": 1, "business_profile_completed": 1},
            ).to_list(length=len(owner_oids))

        kits, owners = await asyncio.gather(
            database["brand_kits"].find(
                {"$or": [{"business_id": {"$in": biz_id_strs}}, {"owner_id": {"$in": owner_str_list}}]},
                {
                    "_id": 1, "business_id": 1, "owner_id": 1, "user_id": 1,
                    "business_name": 1, "business_category": 1, "business_description": 1,
                    "tagline": 1, "logo_url": 1, "city": 1, "website_url": 1,
                    "instagram": 1, "completion_percentage": 1,
                    "brand_kit_completed": 1, "brand_kit_status": 1, "updated_at": 1,
                },
            ).sort("updated_at", -1).to_list(length=400),
            _fetch_owners(),
        )

        kit_by_biz: Dict[str, Dict[str, Any]] = {}
        kit_by_owner: Dict[str, Dict[str, Any]] = {}
        for k in kits:
            bid = str(k.get("business_id") or "")
            oid_k = str(k.get("owner_id") or k.get("user_id") or "")
            if bid:
                if bid not in kit_by_biz or (k.get("logo_url") and not kit_by_biz[bid].get("logo_url")):
                    kit_by_biz[bid] = k
            if oid_k:
                if oid_k not in kit_by_owner or (k.get("brand_kit_completed") and not kit_by_owner[oid_k].get("brand_kit_completed")):
                    kit_by_owner[oid_k] = k

        owner_map: Dict[str, Dict[str, Any]] = {str(u["_id"]): u for u in owners}

        cat_terms = category_match_terms(category)
        search_q = (search or "").strip().lower()
        loc_q = (location or "").strip().lower()
        niches = creator_niches or []

        filtered_by_owner: Dict[str, Dict[str, Any]] = {}
        filtered_no_owner: List[Dict[str, Any]] = []
        seen_biz_ids: Set[str] = set()
        for biz in biz_docs:
            bid_str = str(biz["_id"])
            if bid_str in seen_biz_ids:
                continue
            seen_biz_ids.add(bid_str)
            raw_owner = str(biz.get("owner_id") or biz.get("ownerId") or biz.get("user_id") or biz.get("userId") or "")
            kit = kit_by_biz.get(bid_str) or (kit_by_owner.get(raw_owner) if raw_owner else None)
            owner_user = owner_map.get(raw_owner)
            if not cls._is_business_eligible(biz, kit, owner_user):
                continue

            card = cls._sanitize_business_card(biz, kit, saved_ids, niches)
            if not card:
                continue

            if cat_terms:
                card_cat_low = (card["category"] or "").lower()
                raw_cat_low = (card["raw_category"] or "").lower()
                if card_cat_low not in cat_terms and raw_cat_low not in cat_terms:
                    if not any(term in raw_cat_low or term in card_cat_low for term in cat_terms if len(term) >= 4):
                        continue

            if loc_q and loc_q not in (card["location"] or "").lower():
                continue

            if search_q:
                haystack = " ".join(
                    [
                        card.get("business_name", ""),
                        card.get("category", ""),
                        card.get("raw_category", ""),
                        card.get("description", ""),
                        card.get("tagline", ""),
                        card.get("location", ""),
                    ]
                ).lower()
                if search_q not in haystack:
                    continue

            if raw_owner:
                prev = filtered_by_owner.get(raw_owner)
                if not prev or (card["completion_percentage"], card["match_score"]) > (
                    prev["completion_percentage"], prev["match_score"]
                ):
                    filtered_by_owner[raw_owner] = card
            else:
                filtered_no_owner.append(card)

        filtered: List[Dict[str, Any]] = list(filtered_by_owner.values()) + filtered_no_owner

        filtered.sort(key=lambda x: (x["match_score"], 1 if x["is_verified"] else 0), reverse=True)
        total = len(filtered)
        start = (page - 1) * limit
        paged = filtered[start : start + limit]

        return {
            "businesses": paged,
            "total": total,
            "page": page,
            "limit": limit,
            "has_more": (start + limit) < total,
            "categories": STANDARD_BUSINESS_CATEGORIES,
        }

    # ── Saved Businesses ─────────────────────────────────────────────────────

    @classmethod
    async def save_business(
        cls,
        user_id: str,
        business_id: str,
        notes: Optional[str] = None,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        oid = validate_object_id(business_id, "business_id")
        biz = await database["businesses"].find_one(
            {
                "_id": oid,
                "is_deleted": {"$ne": True},
                "status": {"$nin": ["deleted", "suspended", "inactive"]},
            }
        )
        if not biz:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Business not found")

        now = utc_now()
        bid_str = str(oid)
        existing = await database["influencer_saved_businesses"].find_one(
            {"influencer_id": user_id, "business_id": bid_str}
        )
        clean_notes = sanitize_text(notes, max_len=500) if notes is not None else None

        if existing:
            if clean_notes is not None:
                await database["influencer_saved_businesses"].update_one(
                    {"_id": existing["_id"]},
                    {"$set": {"notes": clean_notes, "updated_at": now}},
                )
            already_saved = True
        else:
            await database["influencer_saved_businesses"].update_one(
                {"influencer_id": user_id, "business_id": bid_str},
                {
                    "$setOnInsert": {
                        "influencer_id": user_id,
                        "business_id": bid_str,
                        "notes": clean_notes or "",
                        "created_at": now,
                    },
                    "$set": {"updated_at": now},
                },
                upsert=True,
            )
            already_saved = False
            biz_name = biz.get("business_name") or biz.get("name") or "Business"
            await cls.record_activity(
                user_id=user_id,
                activity_type="business_saved",
                title=f"Saved {biz_name}",
                description=f"Added {biz_name} to your saved businesses list.",
                meta={"business_id": bid_str, "business_name": biz_name},
                db=database,
            )

        kit = await database["brand_kits"].find_one({"business_id": bid_str})
        card = cls._sanitize_business_card(biz, kit, {bid_str}, []) or {
            "id": bid_str,
            "business_id": bid_str,
            "business_name": biz.get("business_name") or biz.get("name") or "Business",
            "category": normalize_business_category(biz.get("category")),
            "is_saved": True,
        }
        return {
            "saved": True,
            "already_saved": already_saved,
            "business": card,
        }

    @classmethod
    async def remove_saved_business(
        cls,
        user_id: str,
        business_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        oid = validate_object_id(business_id, "business_id")
        bid_str = str(oid)
        res = await database["influencer_saved_businesses"].delete_one(
            {"influencer_id": user_id, "business_id": bid_str}
        )
        if res.deleted_count == 0:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Saved business not found")
        return {"saved": False, "removed": True, "business_id": bid_str}

    @classmethod
    async def check_business_saved(
        cls,
        user_id: str,
        business_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        oid = validate_object_id(business_id, "business_id")
        bid_str = str(oid)
        doc = await database["influencer_saved_businesses"].find_one(
            {"influencer_id": user_id, "business_id": bid_str}, {"_id": 1, "created_at": 1}
        )
        return {
            "business_id": bid_str,
            "saved": bool(doc),
            "saved_at": to_iso(doc["created_at"]) if doc and doc.get("created_at") else None,
        }

    @classmethod
    async def list_saved_businesses(
        cls,
        user_id: str,
        page: int = 1,
        limit: int = 20,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        page = max(1, int(page))
        limit = max(1, min(50, int(limit)))

        total = await database["influencer_saved_businesses"].count_documents({"influencer_id": user_id})
        if total == 0:
            return {"businesses": [], "total": 0, "page": page, "limit": limit, "has_more": False}

        skip = (page - 1) * limit
        saved_docs = await database["influencer_saved_businesses"].find(
            {"influencer_id": user_id}
        ).sort("created_at", -1).skip(skip).limit(limit).to_list(length=limit)

        biz_oids = [ObjectId(s["business_id"]) for s in saved_docs if ObjectId.is_valid(str(s.get("business_id", "")))]
        biz_docs = await database["businesses"].find(
            {"_id": {"$in": biz_oids}, "is_deleted": {"$ne": True}}
        ).to_list(length=len(biz_oids) or 1)
        biz_map = {str(b["_id"]): b for b in biz_docs}

        kits = await database["brand_kits"].find(
            {"business_id": {"$in": [str(oid) for oid in biz_oids]}}
        ).sort("updated_at", -1).to_list(length=200)
        kit_map: Dict[str, Dict[str, Any]] = {}
        for k in kits:
            bid = str(k.get("business_id") or "")
            if bid and bid not in kit_map:
                kit_map[bid] = k

        saved_set = {str(oid) for oid in biz_oids}
        results: List[Dict[str, Any]] = []
        for s in saved_docs:
            bid = str(s.get("business_id") or "")
            biz = biz_map.get(bid)
            if not biz:
                continue
            card = cls._sanitize_business_card(biz, kit_map.get(bid), saved_set, [])
            if not card:
                card = {
                    "id": bid,
                    "business_id": bid,
                    "business_name": biz.get("business_name") or biz.get("name") or "Business",
                    "category": normalize_business_category(biz.get("category")),
                    "location": biz.get("location") or biz.get("city") or "India",
                    "description": biz.get("description") or "",
                    "tagline": "",
                    "logo_url": biz.get("logo_url"),
                    "website_url": biz.get("website") or biz.get("website_url"),
                    "is_saved": True,
                    "is_verified": bool(biz.get("is_verified")),
                    "match_score": 50,
                }
            card["saved_at"] = to_iso(s.get("created_at")) if s.get("created_at") else None
            card["notes"] = s.get("notes") or ""
            results.append(card)

        return {
            "businesses": results,
            "total": total,
            "page": page,
            "limit": limit,
            "has_more": (skip + limit) < total,
        }

    # ── Recent Activity ──────────────────────────────────────────────────────

    @classmethod
    async def record_activity(
        cls,
        user_id: str,
        activity_type: str,
        title: str,
        description: str,
        meta: Optional[Dict[str, Any]] = None,
        dedupe_key: Optional[str] = None,
        created_at: Optional[datetime] = None,
        db: Any = None,
    ) -> Optional[str]:
        database = cls._db(db)
        now = created_at or utc_now()
        doc: Dict[str, Any] = {
            "user_id": user_id,
            "activity_type": activity_type,
            "title": sanitize_text(title, 160),
            "description": sanitize_text(description, 400),
            "meta": meta or {},
            "created_at": now,
        }
        if dedupe_key:
            doc["dedupe_key"] = dedupe_key
            try:
                res = await database["influencer_activities"].update_one(
                    {"user_id": user_id, "dedupe_key": dedupe_key},
                    {"$setOnInsert": doc},
                    upsert=True,
                )
                return str(res.upserted_id) if res.upserted_id else None
            except DuplicateKeyError:
                return None

        res = await database["influencer_activities"].insert_one(doc)
        return str(res.inserted_id)

    @classmethod
    async def list_recent_activities(
        cls,
        user_id: str,
        page: int = 1,
        limit: int = 20,
        profile_doc: Optional[Dict[str, Any]] = None,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        page = max(1, int(page))
        limit = max(1, min(50, int(limit)))
        candidates = _id_candidates(user_id, profile_doc)

        stored_docs = await database["influencer_activities"].find(
            {"user_id": user_id}
        ).sort("created_at", -1).to_list(length=200)

        items: List[Dict[str, Any]] = []
        seen_dedupe: Set[str] = set()

        for d in stored_docs:
            dk = d.get("dedupe_key")
            if dk:
                seen_dedupe.add(str(dk))
            items.append(
                {
                    "id": str(d.get("_id")),
                    "activity_type": d.get("activity_type") or "activity",
                    "title": d.get("title") or "",
                    "description": d.get("description") or "",
                    "timestamp": to_iso(d.get("created_at")),
                    "meta": d.get("meta") or {},
                    "_sort_ts": to_sort_ts(d.get("created_at")),
                }
            )

        # Merge real collaboration / application / notification events not already persisted in influencer_activities
        collabs = await database["collaborations"].find(
            {"influencer_id": {"$in": candidates}}
        ).sort("updated_at", -1).limit(50).to_list(length=50)
        for c in collabs:
            dk = f"collab:{c.get('_id')}:{c.get('status')}"
            if dk in seen_dedupe:
                continue
            seen_dedupe.add(dk)
            st = str(c.get("status") or "updated")
            ts_val = c.get("updated_at") or c.get("created_at")
            items.append(
                {
                    "id": f"collab_{c.get('_id')}",
                    "activity_type": "collaboration_status_changed",
                    "title": f"Collaboration {st.replace('_', ' ').title()}: {c.get('title') or c.get('brand_name') or 'Campaign'}",
                    "description": f"Status updated to {st.replace('_', ' ')}",
                    "timestamp": to_iso(ts_val),
                    "meta": {"collaboration_id": str(c.get("_id")), "status": st},
                    "_sort_ts": to_sort_ts(ts_val),
                }
            )

        apps = await database["campaign_applications"].find(
            {"influencer_id": {"$in": candidates}}
        ).sort("applied_at", -1).limit(50).to_list(length=50)
        for a in apps:
            dk = f"app:{a.get('_id')}"
            if dk in seen_dedupe:
                continue
            seen_dedupe.add(dk)
            ts_val = a.get("updated_at") or a.get("applied_at") or a.get("created_at")
            items.append(
                {
                    "id": f"app_{a.get('_id')}",
                    "activity_type": "deal_applied",
                    "title": f"Application {str(a.get('status') or 'submitted').title()}",
                    "description": f"Campaign application ({str(a.get('status') or 'pending')})",
                    "timestamp": to_iso(ts_val),
                    "meta": {"application_id": str(a.get("_id")), "campaign_id": str(a.get("campaign_id") or "")},
                    "_sort_ts": to_sort_ts(ts_val),
                }
            )

        notifs = await database["user_notifications"].find(
            {"user_id": user_id}
        ).sort("created_at", -1).limit(50).to_list(length=50)
        for n in notifs:
            dk = f"notif:{n.get('_id')}"
            if dk in seen_dedupe:
                continue
            seen_dedupe.add(dk)
            ts_val = n.get("created_at")
            items.append(
                {
                    "id": f"notif_{n.get('_id')}",
                    "activity_type": "notification_received",
                    "title": n.get("title") or "Notification",
                    "description": n.get("message") or "",
                    "timestamp": to_iso(ts_val),
                    "meta": {"notification_id": str(n.get("_id")), "type": n.get("type") or "general"},
                    "_sort_ts": to_sort_ts(ts_val),
                }
            )

        items.sort(key=lambda x: x.get("_sort_ts", 0.0), reverse=True)
        total = len(items)
        start = (page - 1) * limit
        paged = items[start : start + limit]
        for row in paged:
            row.pop("_sort_ts", None)

        return {
            "items": paged,
            "total": total,
            "page": page,
            "limit": limit,
            "has_more": (start + limit) < total,
        }

    # ── Notifications ────────────────────────────────────────────────────────

    @staticmethod
    def _resolve_notification_module(notif_type: str, action_url: Optional[str], meta: Dict[str, Any]) -> Dict[str, Any]:
        enriched = dict(meta or {})
        if enriched.get("module_label"):
            return enriched
        t = (notif_type or "").lower()
        u = (action_url or "").lower()
        module_map = [
            (("ppt", "/ppt-maker"), ("ppt_maker", "PPT")),
            (("brand", "/brand"), ("brand_kit", "Brand Kit")),
            (("support", "/support"), ("support", "Support")),
            (("reel", "/create/reel"), ("ai_reel", "AI Reel")),
            (("photoshoot", "avatar", "/ai-photoshoot"), ("ai_photoshoot", "Photoshoot")),
            (("post", "/ai-post"), ("ai_post", "AI Post")),
            (("website", "/website-builder"), ("website_builder", "Website")),
            (("festival", "/festivals"), ("festivals", "Festivals")),
            (("calendar", "/ai-calendar"), ("ai_calendar", "Calendar")),
            (("credit", "billing", "subscription", "/subscription"), ("credits", "Credits")),
            (("collab", "review", "/collaborations"), ("marketplace", "Marketplace")),
            (("social", "/social"), ("social", "Social")),
        ]
        for keys, (mod, label) in module_map:
            if any(k in t or k in u for k in keys):
                enriched.setdefault("module", mod)
                enriched["module_label"] = label
                return enriched
        enriched.setdefault("module", "general")
        enriched["module_label"] = "System" if t in ("general", "admin", "announcement") else "Update"
        return enriched

    @staticmethod
    def _format_notification(doc: Dict[str, Any]) -> Dict[str, Any]:
        notif_type = doc.get("type") or "general"
        action_url = doc.get("action_url")
        meta = InfluencerDashboardService._resolve_notification_module(
            notif_type, action_url, doc.get("meta") or {}
        )
        return {
            "id": str(doc["_id"]),
            "type": notif_type,
            "title": doc.get("title") or "",
            "message": doc.get("message") or "",
            "is_read": bool(doc.get("is_read", False)),
            "action_url": action_url,
            "meta": meta,
            "created_at": to_iso(doc.get("created_at")),
            "read_at": to_iso(doc.get("read_at")) if doc.get("read_at") else None,
        }

    @classmethod
    async def create_notification_idempotent(
        cls,
        user_id: str,
        notif_type: str,
        title: str,
        message: str,
        dedupe_key: Optional[str] = None,
        action_url: Optional[str] = None,
        meta: Optional[Dict[str, Any]] = None,
        db: Any = None,
    ) -> Optional[Dict[str, Any]]:
        database = cls._db(db)
        now = utc_now()
        doc: Dict[str, Any] = {
            "user_id": user_id,
            "type": notif_type,
            "title": sanitize_text(title, 180),
            "message": sanitize_text(message, 600),
            "is_read": False,
            "action_url": action_url,
            "meta": meta or {},
            "created_at": now,
            "read_at": None,
        }
        if dedupe_key:
            doc["dedupe_key"] = dedupe_key
            try:
                res = await database["user_notifications"].update_one(
                    {"user_id": user_id, "dedupe_key": dedupe_key},
                    {"$setOnInsert": doc},
                    upsert=True,
                )
                target_id = res.upserted_id
                if target_id:
                    created = await database["user_notifications"].find_one({"_id": target_id})
                    formatted = cls._format_notification(created) if created else None
                    if formatted:
                        from app.services.notification_stream import notification_stream
                        notification_stream.publish(
                            str(user_id),
                            "new_notification",
                            {"notification": formatted},
                        )
                    return formatted
                existing = await database["user_notifications"].find_one(
                    {"user_id": user_id, "dedupe_key": dedupe_key}
                )
                return cls._format_notification(existing) if existing else None
            except DuplicateKeyError:
                existing = await database["user_notifications"].find_one(
                    {"user_id": user_id, "dedupe_key": dedupe_key}
                )
                return cls._format_notification(existing) if existing else None

        res = await database["user_notifications"].insert_one(doc)
        doc["_id"] = res.inserted_id
        formatted = cls._format_notification(doc)
        if formatted:
            from app.services.notification_stream import notification_stream
            notification_stream.publish(
                str(user_id),
                "new_notification",
                {"notification": formatted},
            )
        return formatted

    @classmethod
    async def list_notifications(
        cls,
        user_id: str,
        page: int = 1,
        limit: int = 20,
        unread_only: bool = False,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        page = max(1, int(page))
        limit = max(1, min(50, int(limit)))

        query: Dict[str, Any] = {"user_id": user_id}
        if unread_only:
            query["is_read"] = False

        total = await database["user_notifications"].count_documents(query)
        unread_count = await database["user_notifications"].count_documents(
            {"user_id": user_id, "is_read": False}
        )
        skip = (page - 1) * limit
        docs = await database["user_notifications"].find(query).sort(
            "created_at", -1
        ).skip(skip).limit(limit).to_list(length=limit)

        return {
            "notifications": [cls._format_notification(d) for d in docs],
            "unread_count": int(unread_count),
            "total": int(total),
            "page": page,
            "limit": limit,
            "has_more": (skip + limit) < total,
        }

    @classmethod
    async def get_unread_notification_count(cls, user_id: str, db: Any = None) -> int:
        database = cls._db(db)
        return int(
            await database["user_notifications"].count_documents(
                {"user_id": user_id, "is_read": False}
            )
        )

    @classmethod
    async def get_notification_detail(
        cls,
        user_id: str,
        notification_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        oid = validate_object_id(notification_id, "notification_id")
        doc = await database["user_notifications"].find_one({"_id": oid})
        if not doc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
        if str(doc.get("user_id")) != str(user_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to access this notification",
            )
        return cls._format_notification(doc)

    @classmethod
    async def mark_notification_read(
        cls,
        user_id: str,
        notification_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        oid = validate_object_id(notification_id, "notification_id")
        doc = await database["user_notifications"].find_one({"_id": oid})
        if not doc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
        if str(doc.get("user_id")) != str(user_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to modify this notification",
            )

        now = utc_now()
        if not doc.get("is_read"):
            await database["user_notifications"].update_one(
                {"_id": oid, "user_id": user_id},
                {"$set": {"is_read": True, "read_at": now}},
            )
            doc["is_read"] = True
            doc["read_at"] = now

        unread_count = await cls.get_unread_notification_count(user_id, db=database)
        return {
            "notification": cls._format_notification(doc),
            "unread_count": unread_count,
        }

    @classmethod
    async def mark_all_notifications_read(cls, user_id: str, db: Any = None) -> Dict[str, Any]:
        database = cls._db(db)
        now = utc_now()
        res = await database["user_notifications"].update_many(
            {"user_id": user_id, "is_read": False},
            {"$set": {"is_read": True, "read_at": now}},
        )
        return {
            "modified_count": int(res.modified_count),
            "unread_count": 0,
        }

    @classmethod
    async def delete_notification(
        cls,
        user_id: str,
        notification_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = cls._db(db)
        oid = validate_object_id(notification_id, "notification_id")
        doc = await database["user_notifications"].find_one({"_id": oid})
        if not doc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
        if str(doc.get("user_id")) != str(user_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to delete this notification",
            )
        await database["user_notifications"].delete_one({"_id": oid, "user_id": user_id})
        unread_count = await cls.get_unread_notification_count(user_id, db=database)
        return {
            "deleted_id": str(oid),
            "unread_count": unread_count,
        }

    @classmethod
    async def clear_all_notifications(cls, user_id: str, db: Any = None) -> Dict[str, Any]:
        database = cls._db(db)
        res = await database["user_notifications"].delete_many({"user_id": user_id})
        return {
            "deleted_count": int(res.deleted_count),
            "unread_count": 0,
        }

    # ── Unread Chat Count Safe Wrapper ───────────────────────────────────────

    @classmethod
    async def safe_unread_chat_count(cls, user_id: str) -> int:
        try:
            res = await ChatService.get_unread_message_count(user_id)
            if isinstance(res, dict):
                return int(res.get("unread_count") or res.get("count") or 0)
            return int(res or 0)
        except Exception:
            return 0
