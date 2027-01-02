"""Authoritative Marketplace Service connecting Businesses and Influencers.

Covers:
1. Eligible, privacy-safe Influencer discovery for Businesses.
2. Eligible, privacy-safe Business discovery detail for Influencers.
3. Shared Business-Influencer Collaboration Request lifecycle (hiring_requests + collaborations sync).
4. Validated status transitions (PENDING, ACCEPTED, DECLINED, NEGOTIATION, CANCELLED, IN_PROGRESS, COMPLETED).
5. Idempotent dual-sided notifications and single post-acceptance chat conversation creation.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from bson import ObjectId
from fastapi import HTTPException, status

from app.core.database import get_database
from app.services.chat_service import ChatService
from app.services.chat_ws_manager import chat_ws_manager
from app.services.influencer_dashboard_service import (
    InfluencerDashboardService,
    STANDARD_BUSINESS_CATEGORIES,
    calculate_profile_completion_details,
    category_match_terms,
    normalize_business_category,
    safe_float,
    sanitize_string_list,
    sanitize_text,
    to_iso,
    utc_now,
    validate_object_id,
)

logger = logging.getLogger(__name__)

# ── Constants & Status State Machine ─────────────────────────────────────────

PRIVATE_INFLUENCER_FIELDS: Set[str] = {
    "email",
    "phone",
    "phone_number",
    "mobile",
    "whatsapp",
    "password",
    "hashed_password",
    "payout_account",
    "upi_id",
    "bank_details",
    "pan",
    "gst",
    "access_token",
    "refresh_token",
    "token_secret",
    "internal_notes",
    "moderation_notes",
    "admin_notes",
}

ACTIVE_REQUEST_STATUSES: Set[str] = {
    "PENDING",
    "NEGOTIATION",
    "ACCEPTED",
    "IN_PROGRESS",
    "CONTENT_PENDING",
    "SUBMITTED",
    "UNDER_REVIEW",
    "REVISION_REQUESTED",
    "APPROVED",
}
CHAT_ENABLED_STATUSES: Set[str] = {
    "ACCEPTED",
    "IN_PROGRESS",
    "CONTENT_PENDING",
    "SUBMITTED",
    "UNDER_REVIEW",
    "REVISION_REQUESTED",
    "APPROVED",
    "COMPLETED",
}
TERMINAL_STATUSES: Set[str] = {"DECLINED", "CANCELLED", "COMPLETED"}

# Explicit allowed state transitions: (from_status) -> set of allowed next statuses
ALLOWED_TRANSITIONS: Dict[str, Set[str]] = {
    "PENDING": {"ACCEPTED", "DECLINED", "NEGOTIATION", "CANCELLED"},
    "NEGOTIATION": {"ACCEPTED", "DECLINED", "NEGOTIATION", "CANCELLED"},
    "ACCEPTED": {"IN_PROGRESS", "CONTENT_PENDING", "SUBMITTED", "COMPLETED", "CANCELLED"},
    "IN_PROGRESS": {"CONTENT_PENDING", "SUBMITTED", "UNDER_REVIEW", "APPROVED", "COMPLETED", "CANCELLED"},
    "CONTENT_PENDING": {"IN_PROGRESS", "SUBMITTED", "CANCELLED"},
    "SUBMITTED": {"UNDER_REVIEW", "APPROVED", "REVISION_REQUESTED", "COMPLETED", "CANCELLED"},
    "UNDER_REVIEW": {"APPROVED", "REVISION_REQUESTED", "COMPLETED", "CANCELLED"},
    "REVISION_REQUESTED": {"IN_PROGRESS", "CONTENT_PENDING", "SUBMITTED", "CANCELLED"},
    "APPROVED": {"IN_PROGRESS", "COMPLETED", "CANCELLED"},
    "DECLINED": set(),
    "CANCELLED": set(),
    "COMPLETED": set(),
}

LEGACY_TO_CANONICAL_STATUS: Dict[str, str] = {
    "pending": "PENDING",
    "pending_influencer_response": "PENDING",
    "requested": "PENDING",
    "invited": "PENDING",
    "awaiting_influencer": "PENDING",
    "accepted": "ACCEPTED",
    "hired": "ACCEPTED",
    "payment_pending": "ACCEPTED",
    "declined": "DECLINED",
    "rejected": "DECLINED",
    "negotiation": "NEGOTIATION",
    "negotiating": "NEGOTIATION",
    "countered": "NEGOTIATION",
    "counterproposal": "NEGOTIATION",
    "cancelled": "CANCELLED",
    "canceled": "CANCELLED",
    "in_progress": "IN_PROGRESS",
    "active": "IN_PROGRESS",
    "ongoing": "IN_PROGRESS",
    "content_pending": "CONTENT_PENDING",
    "submitted": "SUBMITTED",
    "content_submitted": "SUBMITTED",
    "under_review": "UNDER_REVIEW",
    "in_review": "UNDER_REVIEW",
    "pending_review": "UNDER_REVIEW",
    "revision_requested": "REVISION_REQUESTED",
    "changes_requested": "REVISION_REQUESTED",
    "approved": "APPROVED",
    "completed": "COMPLETED",
    "done": "COMPLETED",
    "finished": "COMPLETED",
    "settled": "COMPLETED",
}


def normalize_collab_status(raw: Optional[str]) -> str:
    if not raw:
        return "PENDING"
    key = str(raw).strip().lower()
    if key in LEGACY_TO_CANONICAL_STATUS:
        return LEGACY_TO_CANONICAL_STATUS[key]
    upper = key.upper()
    if upper in ALLOWED_TRANSITIONS:
        return upper
    return "PENDING"


def _to_collab_collection_status(canonical_status: str) -> str:
    return {
        "ACCEPTED": "accepted",
        "IN_PROGRESS": "in_progress",
        "CONTENT_PENDING": "content_pending",
        "SUBMITTED": "content_submitted",
        "UNDER_REVIEW": "under_review",
        "REVISION_REQUESTED": "revision_requested",
        "APPROVED": "approved",
        "COMPLETED": "completed",
        "CANCELLED": "cancelled",
        "DECLINED": "declined",
    }.get(canonical_status, canonical_status.lower())


class MarketplaceService:
    """Unified service for marketplace discovery and collaboration requests."""

    # ── Eligibility & Sanitization ───────────────────────────────────────────

    @staticmethod
    def _is_influencer_eligible(
        profile_doc: Dict[str, Any],
        user_doc: Optional[Dict[str, Any]],
    ) -> bool:
        """Enforce onboarding completion, required profile fields, suspension & moderation checks."""
        if not profile_doc:
            return False
        if profile_doc.get("is_deleted") is True or profile_doc.get("is_public") is False:
            return False
        if str(profile_doc.get("visibility") or "").lower() in {"private", "hidden", "deleted"}:
            return False
        if str(profile_doc.get("status") or "").lower() in {"deleted", "suspended", "inactive", "banned", "archived"}:
            return False
        if str(profile_doc.get("moderation_status") or "").lower() in {"suspended", "banned", "rejected", "flagged"}:
            return False

        if user_doc:
            if user_doc.get("is_active") is False or user_doc.get("is_suspended") is True or user_doc.get("is_banned") is True:
                return False
            if str(user_doc.get("status") or "").lower() in {"suspended", "banned", "deleted", "inactive"}:
                return False
            if str(user_doc.get("moderation_status") or "").lower() in {"suspended", "banned", "rejected", "flagged"}:
                return False
        else:
            # Manual placeholder rows without an actual user account are not discoverable
            if profile_doc.get("source") == "manual":
                return False

        if str(profile_doc.get("onboarding_status") or "").upper() in {"IN_PROGRESS", "NOT_STARTED"}:
            # Only discoverable if user doc explicitly finalized onboarding
            if not (user_doc and (user_doc.get("onboardingCompleted") is True or user_doc.get("influencer_onboarding_completed") is True)):
                return False

        onboarding_done = bool(
            str(profile_doc.get("onboarding_status") or "").upper() == "COMPLETED"
            or (
                user_doc
                and (
                    user_doc.get("onboardingCompleted") is True
                    or user_doc.get("influencer_onboarding_completed") is True
                    or str(user_doc.get("onboarding_status") or "").lower() == "completed"
                )
            )
        )
        if not onboarding_done:
            return False

        # Must have real display name, handle, and at least one niche
        display_name = (
            profile_doc.get("full_name")
            or profile_doc.get("fullName")
            or profile_doc.get("name")
            or (user_doc.get("name") if user_doc else None)
            or ""
        ).strip()
        username = (profile_doc.get("username") or (user_doc.get("username") if user_doc else None) or "").lstrip("@").strip()
        niches = sanitize_string_list(profile_doc.get("niches"), max_items=10)
        primary_niche = (profile_doc.get("primary_niche") or profile_doc.get("category") or "").strip()

        if len(display_name) < 2 or len(username) < 3:
            return False
        if not niches and not primary_niche:
            return False

        return True

    @staticmethod
    def _extract_verification_from_conns(
        conns: List[Dict[str, Any]],
        profile_doc: Dict[str, Any],
        user_doc: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, bool, str, bool, List[str], Dict[str, Any]]:
        """Separate OAuth social connection status from platform verification status."""
        connected_platforms: List[str] = []
        pending_social = False
        explicit_oauth_verified = False
        sanitized_socials: Dict[str, Any] = {}

        raw_socials = profile_doc.get("social_accounts") if isinstance(profile_doc.get("social_accounts"), dict) else {}
        for plat, val in raw_socials.items():
            if isinstance(val, dict):
                sanitized_socials[plat] = {
                    k: v
                    for k, v in val.items()
                    if k not in {"access_token", "refresh_token", "token_secret", "email", "phone"}
                }

        for conn in conns:
            plat = str(conn.get("platform") or "").strip().lower()
            if not plat:
                continue
            status_low = str(conn.get("status") or "").strip().lower()
            conn_ver = str(conn.get("verification_status") or "").strip().upper()
            is_conn = bool(conn.get("connected")) or status_low in {"connected", "verified"}
            is_oauth_ver = conn_ver == "VERIFIED" or status_low == "verified"

            if is_conn or is_oauth_ver:
                if plat not in connected_platforms:
                    connected_platforms.append(plat)
                if is_oauth_ver:
                    explicit_oauth_verified = True
                existing = sanitized_socials.get(plat) if isinstance(sanitized_socials.get(plat), dict) else {}
                sanitized_socials[plat] = {
                    **existing,
                    "connected": True,
                    "verified": is_oauth_ver,
                    "verification_status": "VERIFIED" if is_oauth_ver else "CONNECTED",
                    "username": conn.get("username") or conn.get("platform_username") or existing.get("username"),
                }
                if conn.get("followers_count") or conn.get("followers"):
                    sanitized_socials[plat]["followers"] = int(conn.get("followers_count") or conn.get("followers"))
            elif conn_ver in {"PENDING", "PENDING_REVIEW"} or status_low == "pending":
                pending_social = True

        social_connected = len(connected_platforms) > 0
        social_connection_status = (
            "CONNECTED" if social_connected else ("PENDING" if pending_social else "NOT_CONNECTED")
        )

        # Platform verification status (never confused with plain social connection)
        raw_plat_ver = str(
            profile_doc.get("platform_verification_status")
            or profile_doc.get("verification_status")
            or (user_doc.get("verification_status") if user_doc else "")
            or ""
        ).strip().upper()
        if raw_plat_ver == "PENDING":
            raw_plat_ver = "PENDING_REVIEW"

        if raw_plat_ver in {"VERIFIED", "PENDING_REVIEW", "REJECTED"}:
            ver_status = raw_plat_ver
        elif explicit_oauth_verified:
            ver_status = "VERIFIED"
        elif pending_social:
            ver_status = "PENDING_REVIEW"
        else:
            ver_status = "UNVERIFIED"

        return ver_status, (ver_status == "VERIFIED"), social_connection_status, social_connected, connected_platforms, sanitized_socials

    @classmethod
    def _sanitize_influencer_card(
        cls,
        profile_doc: Dict[str, Any],
        user_doc: Optional[Dict[str, Any]],
        conns: List[Dict[str, Any]],
        shortlisted_ids: Set[str],
        include_full_portfolio: bool = True,
    ) -> Dict[str, Any]:
        uid = str(profile_doc.get("user_id") or (user_doc.get("_id") if user_doc else profile_doc.get("_id")))
        pid = str(profile_doc.get("_id") or uid)
        display_name = (
            profile_doc.get("full_name")
            or profile_doc.get("fullName")
            or profile_doc.get("name")
            or (user_doc.get("name") if user_doc else "")
            or ""
        ).strip()
        username = (profile_doc.get("username") or (user_doc.get("username") if user_doc else "") or "").lstrip("@").strip()
        bio = (profile_doc.get("bio") or "").strip()
        location = (profile_doc.get("location") or profile_doc.get("city") or "").strip()
        if any(bad in location.lower() for bad in {"none", "null"}):
            location = ""

        niches = sanitize_string_list(profile_doc.get("niches"), max_items=10)
        primary_niche = (profile_doc.get("primary_niche") or profile_doc.get("category") or (niches[0] if niches else "")).strip()
        if primary_niche and primary_niche not in niches:
            niches = [primary_niche] + niches

        profile_image = (
            profile_doc.get("profile_image")
            or profile_doc.get("profileImageUrl")
            or (user_doc.get("profileImageUrl") if user_doc else None)
            or (user_doc.get("image") if user_doc else None)
            or None
        )
        banner_image = (
            profile_doc.get("banner_image")
            or profile_doc.get("cover_image")
            or profile_doc.get("coverImageUrl")
            or None
        )
        if not include_full_portfolio and isinstance(banner_image, str) and (
            banner_image.startswith("data:image/") or len(banner_image) > 2000
        ):
            banner_image = None

        ver_status, is_verified, social_conn_status, social_connected, connected_platforms, sanitized_socials = (
            cls._extract_verification_from_conns(conns, profile_doc, user_doc)
        )
        comp = calculate_profile_completion_details(profile_doc, user_doc, conns)

        raw_portfolio = profile_doc.get("portfolio") if isinstance(profile_doc.get("portfolio"), list) else []
        full_portfolio: List[Dict[str, Any]] = []
        for item in raw_portfolio:
            if isinstance(item, dict):
                item_url = item.get("url") or item.get("media_url") or item.get("image_url") or item.get("video_url") or ""
                item_type = str(item.get("media_type") or item.get("type") or "post").lower()
                full_portfolio.append(
                    {
                        "id": str(item.get("id") or ""),
                        "title": item.get("title") or "Work Sample",
                        "description": item.get("description") or item.get("caption") or "",
                        "caption": item.get("caption") or item.get("description") or "",
                        "category": item.get("category") or "",
                        "url": item_url,
                        "media_url": item_url,
                        "image_url": item.get("image_url") or (item_url if item_type == "image" else None),
                        "video_url": item.get("video_url") or (item_url if item_type == "video" else None),
                        "type": item_type,
                        "media_type": item_type,
                        "platform": item.get("platform") or "",
                        "thumbnail_url": item.get("thumbnail_url") or (item_url if item_type == "image" else None),
                        "created_at": item.get("created_at"),
                        "updated_at": item.get("updated_at"),
                    }
                )
        portfolio_preview = full_portfolio[:4]

        # Audience & engagement metrics ONLY when genuine connected/verified data exists
        conn_followers = sum(
            int(c.get("followers_count") or c.get("followers") or 0)
            for c in conns
            if str(c.get("status") or "").lower() in {"verified", "connected"} or c.get("connected") is True
        )
        stored_followers = int(profile_doc.get("follower_count") or profile_doc.get("followers") or 0)
        real_followers: Optional[int] = (
            conn_followers
            if conn_followers > 0
            else (stored_followers if ((is_verified or social_connected) and stored_followers > 0) else None)
        )

        stored_eng = profile_doc.get("engagement_rate")
        real_engagement: Optional[float] = (
            round(float(stored_eng), 2)
            if ((is_verified or social_connected) and stored_eng is not None and float(stored_eng) > 0)
            else None
        )

        card = {
            "id": uid,
            "influencer_id": uid,
            "user_id": uid,
            "profile_id": pid,
            "display_name": display_name,
            "full_name": display_name,
            "fullName": display_name,
            "username": username,
            "profile_image": profile_image,
            "banner_image": banner_image,
            "bio": bio,
            "location": location,
            "niches": niches,
            "niche": primary_niche,
            "primary_niche": primary_niche,
            "category": normalize_business_category(primary_niche) if primary_niche else "",
            "portfolio": full_portfolio if include_full_portfolio else portfolio_preview,
            "portfolio_preview": portfolio_preview,
            "portfolio_count": len(full_portfolio),
            "social_connected": social_connected,
            "social_connection_status": social_conn_status,
            "verification_status": ver_status,
            "is_verified": is_verified,
            "connected_platforms": connected_platforms,
            "social_accounts": sanitized_socials,
            "follower_count": real_followers,
            "engagement_rate": real_engagement,
            "metrics_verified": bool(real_followers is not None or real_engagement is not None),
            "completion_percentage": comp["completion_percentage"],
            "profile_completion_status": "COMPLETE" if comp["completion_percentage"] == 100 else "PARTIAL",
            "expected_rate": float(profile_doc["expectedPricePerPost"]) if profile_doc.get("expectedPricePerPost") else (
                float(profile_doc["expected_rate"]) if profile_doc.get("expected_rate") else None
            ),
            "is_shortlisted": uid in shortlisted_ids or pid in shortlisted_ids,
            "average_rating": round(float(profile_doc.get("average_rating") or 0.0), 2),
            "total_reviews": int(profile_doc.get("total_reviews") or 0),
            "reputation_score": int(profile_doc.get("reputation_score") or 0),
            "created_at": to_iso(profile_doc.get("created_at")) if profile_doc.get("created_at") else None,
        }
        for priv in PRIVATE_INFLUENCER_FIELDS:
            card.pop(priv, None)
        return card

    # ── Business -> Influencer Discovery ─────────────────────────────────────

    @classmethod
    async def discover_influencers(
        cls,
        business_user_id: str,
        search: Optional[str] = None,
        niche: Optional[str] = None,
        location: Optional[str] = None,
        verification_status: Optional[str] = None,
        is_verified: Optional[bool] = None,
        platform: Optional[str] = None,
        min_followers: Optional[int] = None,
        max_followers: Optional[int] = None,
        min_engagement: Optional[float] = None,
        sort_by: Optional[str] = "completion",
        page: int = 1,
        limit: int = 24,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        page = max(1, int(page))
        limit = max(1, min(100, int(limit)))

        biz_doc = await cls._find_business_for_owner(business_user_id, database)
        shortlisted_ids: Set[str] = set()
        if biz_doc:
            sl_docs = await database["influencer_shortlists"].find(
                {"business_id": str(biz_doc["_id"])}
            ).to_list(length=500)
            shortlisted_ids = {str(s["influencer_id"]) for s in sl_docs if s.get("influencer_id")}

        profiles = await database["influencer_profiles"].find(
            {
                "is_deleted": {"$ne": True},
                "is_public": {"$ne": False},
                "visibility": {"$nin": ["private", "hidden", "deleted"]},
                "status": {"$nin": ["deleted", "suspended", "inactive", "banned", "archived"]},
            }
        ).sort("updated_at", -1).to_list(length=600)

        if not profiles:
            return {
                "items": [],
                "pagination": {"page": page, "limit": limit, "total": 0, "total_pages": 1, "has_more": False},
            }

        user_oids: List[ObjectId] = []
        user_id_strs: List[str] = []
        for p in profiles:
            uid = str(p.get("user_id") or "")
            if uid:
                user_id_strs.append(uid)
                if ObjectId.is_valid(uid):
                    user_oids.append(ObjectId(uid))

        user_map: Dict[str, Dict[str, Any]] = {}
        conns_by_user: Dict[str, List[Dict[str, Any]]] = {}
        if user_id_strs:
            user_projection = {
                "password": 0,
                "hashed_password": 0,
                "instagram_access_token": 0,
                "facebook_access_token": 0,
                "linkedin_access_token": 0,
            }
            u_task = (
                database["users"].find({"_id": {"$in": user_oids}}, user_projection).to_list(length=len(user_oids))
                if user_oids
                else asyncio.sleep(0, result=[])
            )
            c_task = database["influencer_social_connections"].find(
                {"user_id": {"$in": user_id_strs}},
                {"access_token": 0, "refresh_token": 0},
            ).to_list(length=1000)
            u_docs, conn_docs = await asyncio.gather(u_task, c_task)
            user_map = {str(u["_id"]): u for u in u_docs}
            for c in conn_docs:
                conns_by_user.setdefault(str(c.get("user_id") or ""), []).append(c)

        search_q = (search or "").strip().lower()
        niche_terms = category_match_terms(niche)
        niche_raw_low = (niche or "").strip().lower()
        loc_q = (location or "").strip().lower()
        ver_filter = (verification_status or "").strip().upper()
        plat_q = (platform or "").strip().lower()

        filtered: List[Dict[str, Any]] = []
        seen_user_ids: Set[str] = set()
        for prof in profiles:
            uid = str(prof.get("user_id") or "")
            if not uid or uid in seen_user_ids:
                continue
            user_doc = user_map.get(uid)
            if not cls._is_influencer_eligible(prof, user_doc):
                continue
            seen_user_ids.add(uid)

            card = cls._sanitize_influencer_card(
                prof, user_doc, conns_by_user.get(uid, []), shortlisted_ids, include_full_portfolio=False
            )

            if search_q:
                hay = " ".join(
                    [
                        card.get("display_name", ""),
                        card.get("username", ""),
                        card.get("bio", ""),
                    ]
                ).lower()
                if search_q not in hay:
                    continue

            if niche_raw_low and niche_raw_low not in {"all", "all categories"}:
                card_niches_low = {n.lower() for n in card.get("niches", [])}
                card_cat_low = (card.get("category") or "").lower()
                card_prim_low = (card.get("primary_niche") or "").lower()
                matched_niche = (
                    niche_raw_low in card_niches_low
                    or niche_raw_low in card_prim_low
                    or niche_raw_low in card_cat_low
                    or bool(niche_terms & (card_niches_low | {card_cat_low, card_prim_low}))
                    or any(niche_raw_low in n for n in card_niches_low)
                )
                if not matched_niche:
                    continue

            if loc_q and loc_q not in {"all", "all locations"}:
                if loc_q not in (card.get("location") or "").lower():
                    continue

            if ver_filter and ver_filter != "ALL":
                eff_ver_filter = "PENDING_REVIEW" if ver_filter == "PENDING" else ver_filter
                if card["verification_status"] != eff_ver_filter:
                    continue

            if is_verified is not None:
                if card["is_verified"] is not is_verified:
                    continue

            if plat_q and plat_q != "all":
                has_plat = plat_q in [p.lower() for p in card.get("connected_platforms", [])] or (
                    isinstance(card.get("social_accounts", {}).get(plat_q), dict)
                    and bool(card["social_accounts"][plat_q].get("url") or card["social_accounts"][plat_q].get("handle") or card["social_accounts"][plat_q].get("connected"))
                )
                if not has_plat:
                    continue

            if min_followers is not None:
                if (card.get("follower_count") or 0) < min_followers:
                    continue
            if max_followers is not None:
                if (card.get("follower_count") or 0) > max_followers:
                    continue
            if min_engagement is not None:
                if (card.get("engagement_rate") or 0.0) < min_engagement:
                    continue

            filtered.append(card)

        sort_key = (sort_by or "completion").strip().lower()
        if sort_key in {"followers", "followers_desc"}:
            filtered.sort(key=lambda x: (x.get("follower_count") or 0, x["completion_percentage"]), reverse=True)
        elif sort_key in {"engagement", "engagement_desc"}:
            filtered.sort(key=lambda x: (x.get("engagement_rate") or 0.0, x["completion_percentage"]), reverse=True)
        elif sort_key == "name_asc":
            filtered.sort(key=lambda x: (x.get("display_name") or "").lower())
        elif sort_key == "verified":
            filtered.sort(key=lambda x: (1 if x["is_verified"] else 0, x["completion_percentage"]), reverse=True)
        elif sort_key == "recent":
            filtered.sort(key=lambda x: x.get("created_at") or "", reverse=True)
        else:
            filtered.sort(
                key=lambda x: (1 if x["is_verified"] else 0, x["completion_percentage"], x["portfolio_count"]),
                reverse=True,
            )

        total = len(filtered)
        total_pages = max(1, math.ceil(total / limit))
        start = (page - 1) * limit
        paged = filtered[start : start + limit]

        return {
            "items": paged,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "total_pages": total_pages,
                "has_more": (start + limit) < total,
            },
        }

    @classmethod
    async def get_public_influencer_detail(
        cls,
        business_user_id: str,
        influencer_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        prof = await cls._find_influencer_profile(influencer_id, database)
        if not prof:
            raise HTTPException(status_code=404, detail="Influencer not found")
        uid = str(prof.get("user_id") or "")
        user_doc = await database["users"].find_one({"_id": ObjectId(uid)}) if ObjectId.is_valid(uid) else None
        if not cls._is_influencer_eligible(prof, user_doc):
            raise HTTPException(status_code=404, detail="Influencer profile is not currently available")

        conns = await database["influencer_social_connections"].find({"user_id": uid}).to_list(length=20)
        biz_doc = await cls._find_business_for_owner(business_user_id, database)
        shortlisted: Set[str] = set()
        if biz_doc:
            sl = await database["influencer_shortlists"].find_one({"business_id": str(biz_doc["_id"]), "influencer_id": uid})
            if sl:
                shortlisted.add(uid)
        return cls._sanitize_influencer_card(prof, user_doc, conns, shortlisted)

    @classmethod
    async def get_public_business_detail(
        cls,
        influencer_user_id: str,
        business_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        oid = validate_object_id(business_id, "business_id")
        biz = await database["businesses"].find_one({"_id": oid})
        if not biz:
            raise HTTPException(status_code=404, detail="Business not found")

        raw_owner = str(biz.get("owner_id") or biz.get("ownerId") or biz.get("user_id") or biz.get("userId") or "")
        kit = await database["brand_kits"].find_one({"business_id": str(oid)})
        if not kit and raw_owner:
            kit = await database["brand_kits"].find_one({"owner_id": raw_owner})
        owner_user = await database["users"].find_one({"_id": ObjectId(raw_owner)}) if ObjectId.is_valid(raw_owner) else None
        if not InfluencerDashboardService._is_business_eligible(biz, kit, owner_user):
            raise HTTPException(status_code=404, detail="Business profile is not currently available")

        saved_doc = await database["influencer_saved_businesses"].find_one(
            {"influencer_id": influencer_user_id, "business_id": str(oid)}
        )
        saved_ids = {str(oid)} if saved_doc else set()
        card = InfluencerDashboardService._sanitize_business_card(biz, kit, saved_ids, [])
        if not card:
            raise HTTPException(status_code=404, detail="Business profile is not currently available")
        return card

    # ── Participant & Profile Lookups ────────────────────────────────────────

    @staticmethod
    async def _find_business_for_owner(user_id: str, database: Any) -> Optional[Dict[str, Any]]:
        uid_str = str(user_id)
        or_clauses: List[Dict[str, Any]] = [
            {"owner_id": uid_str},
            {"ownerId": uid_str},
            {"user_id": uid_str},
            {"userId": uid_str},
        ]
        if ObjectId.is_valid(uid_str):
            oid = ObjectId(uid_str)
            or_clauses.extend([{"owner_id": oid}, {"ownerId": oid}, {"user_id": oid}, {"userId": oid}])
        return await database["businesses"].find_one({"$or": or_clauses, "is_deleted": {"$ne": True}})

    @staticmethod
    async def _find_influencer_profile(influencer_id: str, database: Any) -> Optional[Dict[str, Any]]:
        raw = str(influencer_id).strip()
        if not raw:
            return None
        prof = await database["influencer_profiles"].find_one({"user_id": raw})
        if prof:
            return prof
        if ObjectId.is_valid(raw):
            return await database["influencer_profiles"].find_one({"_id": ObjectId(raw)})
        return None

    @staticmethod
    def _extract_business_owner_id(biz: Dict[str, Any]) -> str:
        return str(biz.get("owner_id") or biz.get("ownerId") or biz.get("user_id") or biz.get("userId") or "")

    @classmethod
    async def _resolve_business_and_kit(
        cls,
        business_identifier: str,
        database: Any,
    ) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        raw = str(business_identifier or "").strip()
        if not raw:
            return None, None, None
        biz = None
        if ObjectId.is_valid(raw):
            biz = await database["businesses"].find_one({"_id": ObjectId(raw), "is_deleted": {"$ne": True}})
        if not biz:
            biz = await cls._find_business_for_owner(raw, database)
        if not biz:
            return None, None, None
        biz_id = str(biz["_id"])
        owner_id = cls._extract_business_owner_id(biz)
        kit_or: List[Dict[str, Any]] = [{"business_id": biz_id}, {"business_id": biz["_id"]}]
        if owner_id:
            kit_or.append({"owner_id": owner_id})
            if ObjectId.is_valid(owner_id):
                kit_or.append({"owner_id": ObjectId(owner_id)})
        kit = await database["brand_kits"].find_one({"$or": kit_or})
        owner_user = (
            await database["users"].find_one({"_id": ObjectId(owner_id)})
            if owner_id and ObjectId.is_valid(owner_id)
            else None
        )
        return biz, kit, owner_user

    @classmethod
    async def get_influencer_verification_status(
        cls,
        business_user_id: str,
        influencer_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        card = await cls.get_public_influencer_detail(business_user_id, influencer_id, db=database)
        return {
            "influencer_id": card["id"],
            "user_id": card["user_id"],
            "full_name": card["full_name"],
            "username": card["username"],
            "verification_status": card["verification_status"],
            "is_verified": card["is_verified"],
            "social_connection_status": card.get("social_connection_status", "NOT_CONNECTED"),
            "connected_platforms": card.get("connected_platforms", []),
            "profile_completion_percentage": card.get("profile_completion_percentage", 0),
        }

    @staticmethod
    async def _broadcast_ws_event(user_ids: List[str], event_type: str, payload: Dict[str, Any]) -> None:
        seen = set()
        for uid in user_ids:
            u = str(uid or "").strip()
            if not u or u in seen:
                continue
            seen.add(u)
            try:
                await chat_ws_manager.send_to_user(u, {"type": event_type, "data": payload})
            except Exception as exc:
                logger.debug("WS broadcast skipped for %s (%s): %s", u, event_type, exc)

    # ── Shared Collaboration Request System ──────────────────────────────────

    @classmethod
    async def create_collaboration_request(
        cls,
        business_user_id: str,
        payload_data: Dict[str, Any],
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        now = utc_now()

        # 1. Verify business owner & eligibility
        biz = await cls._find_business_for_owner(business_user_id, database)
        if not biz:
            raise HTTPException(status_code=400, detail="Complete your business profile before sending collaboration requests.")
        biz_id = str(biz["_id"])
        kit_or: List[Dict[str, Any]] = [{"business_id": biz_id}, {"business_id": biz["_id"]}]
        if ObjectId.is_valid(str(business_user_id)):
            kit_or.extend([{"owner_id": str(business_user_id)}, {"owner_id": ObjectId(str(business_user_id))}])
        kit = await database["brand_kits"].find_one({"$or": kit_or})
        owner_user = await database["users"].find_one({"_id": ObjectId(business_user_id)}) if ObjectId.is_valid(business_user_id) else None
        if not InfluencerDashboardService._is_business_eligible(biz, kit, owner_user):
            raise HTTPException(status_code=400, detail="Business onboarding must be completed before initiating collaborations.")

        # 2. Verify target influencer exists and is eligible
        raw_inf_id = str(payload_data.get("influencer_id") or "").strip()
        prof = await cls._find_influencer_profile(raw_inf_id, database)
        if not prof:
            raise HTTPException(status_code=404, detail="Target influencer profile not found.")
        inf_user_id = str(prof.get("user_id") or "")
        inf_profile_id = str(prof.get("_id"))
        if inf_user_id == str(business_user_id):
            raise HTTPException(status_code=400, detail="Cannot send a collaboration request to your own account.")

        inf_user_doc = await database["users"].find_one({"_id": ObjectId(inf_user_id)}) if ObjectId.is_valid(inf_user_id) else None
        if not cls._is_influencer_eligible(prof, inf_user_doc):
            raise HTTPException(status_code=400, detail="Influencer profile is incomplete or unavailable for collaborations.")

        # 3. Validate campaign & deliverables
        campaign_title = sanitize_text(
            payload_data.get("campaign_title") or payload_data.get("campaign_name") or payload_data.get("title") or "",
            200,
        )
        if len(campaign_title) < 3:
            raise HTTPException(status_code=400, detail="Campaign title must be at least 3 characters long.")

        campaign_description = sanitize_text(
            payload_data.get("campaign_description")
            or payload_data.get("campaign_objectives")
            or payload_data.get("description")
            or "",
            3000,
        )
        deliverables = sanitize_string_list(payload_data.get("deliverables"), max_items=20, max_item_len=160)
        if not deliverables:
            deliverables = ["1 Sponsored Post"]

        budget = round(safe_float(payload_data.get("proposed_budget") or payload_data.get("proposed_compensation") or 0.0), 2)
        if budget < 0:
            raise HTTPException(status_code=400, detail="Proposed budget cannot be negative.")

        campaign_id = sanitize_text(payload_data.get("campaign_id"), 100) or None
        campaign_title_key = campaign_title.lower().strip()

        # 4. Prevent duplicate active request for same campaign & influencer
        existing_docs = await database["hiring_requests"].find(
            {
                "business_id": biz_id,
                "influencer_user_id": inf_user_id,
            }
        ).to_list(length=50)
        for ex in existing_docs:
            ex_status = normalize_collab_status(ex.get("status"))
            if ex_status not in ACTIVE_REQUEST_STATUSES:
                continue
            same_camp_id = bool(campaign_id and str(ex.get("campaign_id") or "") == campaign_id)
            ex_title_key = str(ex.get("campaign_title_key") or ex.get("campaign_title") or ex.get("campaign_name") or "").lower().strip()
            if same_camp_id or ex_title_key == campaign_title_key:
                raise HTTPException(
                    status_code=409,
                    detail="An active collaboration request already exists for this campaign and influencer.",
                )

        biz_name = (
            (kit.get("business_name") if kit else None)
            or biz.get("business_name")
            or biz.get("name")
            or "Partner Business"
        ).strip()
        inf_name = (prof.get("full_name") or prof.get("fullName") or prof.get("name") or prof.get("username") or "").strip()
        inf_username = (prof.get("username") or "").lstrip("@").strip()

        platforms = sanitize_string_list(payload_data.get("platforms"), max_items=10, max_item_len=40)
        social_platform = sanitize_text(payload_data.get("social_platform"), 40)
        if social_platform and social_platform not in platforms:
            platforms = [social_platform] + platforms
        if not platforms:
            platforms = ["Instagram"]

        start_dt = sanitize_text(payload_data.get("proposed_start_date") or payload_data.get("start_date"), 60) or None
        end_dt = sanitize_text(payload_data.get("proposed_end_date") or payload_data.get("end_date"), 60) or None
        notes_val = sanitize_text(payload_data.get("additional_notes") or payload_data.get("additional_requirements"), 2000) or None
        collab_type = sanitize_text(payload_data.get("collaboration_type"), 100) or None

        hr_doc: Dict[str, Any] = {
            "business_id": biz_id,
            "hirer_id": str(business_user_id),
            "business_name": biz_name,
            "business_category": normalize_business_category((kit.get("business_category") if kit else None) or biz.get("category")),
            "business_logo": (kit.get("logo_url") if kit else None) or biz.get("logo_url") or biz.get("logo") or None,
            "business_location": biz.get("location") or biz.get("city") or "India",
            "influencer_id": inf_profile_id,
            "influencer_user_id": inf_user_id,
            "influencer_name": inf_name,
            "influencer_username": inf_username,
            "direction": "BUSINESS_TO_INFLUENCER",
            "initiator_user_id": str(business_user_id),
            "initiator_role": "business",
            "recipient_user_id": inf_user_id,
            "recipient_role": "influencer",
            "campaign_id": campaign_id,
            "campaign_title": campaign_title,
            "campaign_name": campaign_title,
            "campaign_title_key": campaign_title_key,
            "campaign_description": campaign_description,
            "campaign_objectives": campaign_description,
            "collaboration_type": collab_type,
            "product_or_service": sanitize_text(payload_data.get("product_or_service"), 400),
            "deliverables": deliverables,
            "social_platform": platforms[0],
            "platforms": platforms,
            "proposed_budget": budget,
            "proposed_compensation": budget,
            "agreed_budget": budget,
            "currency": sanitize_text(payload_data.get("currency") or "INR", 10) or "INR",
            "expected_timeline": sanitize_text(payload_data.get("expected_timeline"), 200) or None,
            "start_date": start_dt,
            "end_date": end_dt,
            "proposed_start_date": start_dt,
            "proposed_end_date": end_dt,
            "additional_requirements": notes_val,
            "additional_notes": notes_val,
            "special_instructions": notes_val,
            "status": "PENDING",
            "initiated_by": "business",
            "awaiting_response_from": "influencer",
            "negotiation_round": 0,
            "counterproposal": None,
            "negotiation_history": [],
            "influencer_response": None,
            "revision": 1,
            "conversation_id": None,
            "collaboration_id": None,
            "chat_active": False,
            "audit_trail": [
                {
                    "action": "created",
                    "status": "PENDING",
                    "by_user_id": str(business_user_id),
                    "by_role": "business",
                    "direction": "BUSINESS_TO_INFLUENCER",
                    "proposed_budget": budget,
                    "note": "Collaboration request sent to influencer.",
                    "timestamp": to_iso(now),
                }
            ],
            "created_at": now,
            "updated_at": now,
        }

        res = await database["hiring_requests"].insert_one(hr_doc)
        hr_doc["_id"] = res.inserted_id
        hr_id = str(res.inserted_id)
        await database["hiring_requests"].update_one(
            {"_id": res.inserted_id},
            {"$set": {"hiring_request_id": hr_id, "request_id": hr_id}},
        )
        hr_doc["hiring_request_id"] = hr_id
        hr_doc["request_id"] = hr_id

        # Dual-sided idempotent notifications + activity
        await cls._emit_collaboration_notifications(
            hr_doc=hr_doc,
            event_label="created",
            inf_title=f"New Collaboration Request from {biz_name}",
            inf_msg=f"{biz_name} sent a collaboration request for '{campaign_title}' (Budget: ₹{budget:,.0f}).",
            biz_title=f"Collaboration Request Sent to {inf_name or inf_username}",
            biz_msg=f"Your request for '{campaign_title}' was sent and is awaiting creator response.",
            db=database,
        )

        formatted = await cls.format_collaboration_request(hr_doc, viewer_user_id=str(business_user_id), viewer_role="business", db=database)
        await cls._broadcast_ws_event([inf_user_id, str(business_user_id)], "collaboration_request_created", formatted)
        return formatted

    @classmethod
    async def create_influencer_to_business_request(
        cls,
        influencer_user_id: str,
        payload_data: Dict[str, Any],
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        now = utc_now()

        # 1. Verify influencer profile & eligibility
        prof = await cls._find_influencer_profile(str(influencer_user_id), database)
        if not prof:
            raise HTTPException(status_code=400, detail="Complete your influencer profile before sending collaboration requests.")
        inf_user_doc = (
            await database["users"].find_one({"_id": ObjectId(str(influencer_user_id))})
            if ObjectId.is_valid(str(influencer_user_id))
            else None
        )
        if not cls._is_influencer_eligible(prof, inf_user_doc):
            raise HTTPException(status_code=400, detail="Influencer onboarding must be completed before initiating collaborations.")
        inf_user_id = str(prof.get("user_id") or influencer_user_id)
        inf_profile_id = str(prof.get("_id"))

        # 2. Verify target business exists & is eligible
        raw_biz_id = str(payload_data.get("business_id") or "").strip()
        if not raw_biz_id:
            raise HTTPException(status_code=400, detail="business_id is required to send a collaboration request to a business.")
        biz, kit, owner_user = await cls._resolve_business_and_kit(raw_biz_id, database)
        if not biz:
            raise HTTPException(status_code=404, detail="Target business profile not found.")
        biz_id = str(biz["_id"])
        biz_owner_id = cls._extract_business_owner_id(biz)
        if not biz_owner_id:
            raise HTTPException(status_code=400, detail="Target business does not have an active owner account.")
        if biz_owner_id == inf_user_id:
            raise HTTPException(status_code=400, detail="Cannot send a collaboration request to your own account.")
        if not InfluencerDashboardService._is_business_eligible(biz, kit, owner_user):
            raise HTTPException(status_code=400, detail="Target business profile is incomplete or unavailable for collaborations.")

        # 3. Validate campaign & deliverables
        campaign_title = sanitize_text(
            payload_data.get("campaign_title") or payload_data.get("campaign_name") or payload_data.get("title") or "",
            200,
        )
        if len(campaign_title) < 3:
            raise HTTPException(status_code=400, detail="Campaign title must be at least 3 characters long.")

        campaign_description = sanitize_text(
            payload_data.get("campaign_description")
            or payload_data.get("campaign_objectives")
            or payload_data.get("description")
            or "",
            3000,
        )
        deliverables = sanitize_string_list(payload_data.get("deliverables"), max_items=20, max_item_len=160)
        if not deliverables:
            deliverables = ["1 Sponsored Post"]

        budget = round(safe_float(payload_data.get("proposed_budget") or payload_data.get("proposed_compensation") or 0.0), 2)
        if budget < 0:
            raise HTTPException(status_code=400, detail="Proposed budget cannot be negative.")

        campaign_id = sanitize_text(payload_data.get("campaign_id"), 100) or None
        campaign_title_key = campaign_title.lower().strip()

        # 4. Prevent duplicate active request for same campaign & business
        existing_docs = await database["hiring_requests"].find(
            {
                "business_id": biz_id,
                "influencer_user_id": inf_user_id,
            }
        ).to_list(length=50)
        for ex in existing_docs:
            ex_status = normalize_collab_status(ex.get("status"))
            if ex_status not in ACTIVE_REQUEST_STATUSES:
                continue
            same_camp_id = bool(campaign_id and str(ex.get("campaign_id") or "") == campaign_id)
            ex_title_key = str(ex.get("campaign_title_key") or ex.get("campaign_title") or ex.get("campaign_name") or "").lower().strip()
            if same_camp_id or ex_title_key == campaign_title_key:
                raise HTTPException(
                    status_code=409,
                    detail="An active collaboration request already exists for this campaign and business.",
                )

        biz_name = (
            (kit.get("business_name") if kit else None)
            or biz.get("business_name")
            or biz.get("name")
            or "Partner Business"
        ).strip()
        inf_name = (prof.get("full_name") or prof.get("fullName") or prof.get("name") or prof.get("username") or "").strip()
        inf_username = (prof.get("username") or "").lstrip("@").strip()

        platforms = sanitize_string_list(payload_data.get("platforms"), max_items=10, max_item_len=40)
        social_platform = sanitize_text(payload_data.get("social_platform"), 40)
        if social_platform and social_platform not in platforms:
            platforms = [social_platform] + platforms
        if not platforms:
            platforms = ["Instagram"]

        start_dt = sanitize_text(payload_data.get("proposed_start_date") or payload_data.get("start_date"), 60) or None
        end_dt = sanitize_text(payload_data.get("proposed_end_date") or payload_data.get("end_date"), 60) or None
        notes_val = sanitize_text(payload_data.get("additional_notes") or payload_data.get("additional_requirements"), 2000) or None
        collab_type = sanitize_text(payload_data.get("collaboration_type"), 100) or None

        hr_doc: Dict[str, Any] = {
            "business_id": biz_id,
            "hirer_id": biz_owner_id,
            "business_name": biz_name,
            "business_category": normalize_business_category((kit.get("business_category") if kit else None) or biz.get("category")),
            "business_logo": (kit.get("logo_url") if kit else None) or biz.get("logo_url") or biz.get("logo") or None,
            "business_location": biz.get("location") or biz.get("city") or "India",
            "influencer_id": inf_profile_id,
            "influencer_user_id": inf_user_id,
            "influencer_name": inf_name,
            "influencer_username": inf_username,
            "direction": "INFLUENCER_TO_BUSINESS",
            "initiator_user_id": inf_user_id,
            "initiator_role": "influencer",
            "recipient_user_id": biz_owner_id,
            "recipient_role": "business",
            "campaign_id": campaign_id,
            "campaign_title": campaign_title,
            "campaign_name": campaign_title,
            "campaign_title_key": campaign_title_key,
            "campaign_description": campaign_description,
            "campaign_objectives": campaign_description,
            "collaboration_type": collab_type,
            "product_or_service": sanitize_text(payload_data.get("product_or_service"), 400),
            "deliverables": deliverables,
            "social_platform": platforms[0],
            "platforms": platforms,
            "proposed_budget": budget,
            "proposed_compensation": budget,
            "agreed_budget": budget,
            "currency": sanitize_text(payload_data.get("currency") or "INR", 10) or "INR",
            "expected_timeline": sanitize_text(payload_data.get("expected_timeline"), 200) or None,
            "start_date": start_dt,
            "end_date": end_dt,
            "proposed_start_date": start_dt,
            "proposed_end_date": end_dt,
            "additional_requirements": notes_val,
            "additional_notes": notes_val,
            "special_instructions": notes_val,
            "status": "PENDING",
            "initiated_by": "influencer",
            "awaiting_response_from": "business",
            "negotiation_round": 0,
            "counterproposal": None,
            "negotiation_history": [],
            "influencer_response": None,
            "revision": 1,
            "conversation_id": None,
            "collaboration_id": None,
            "chat_active": False,
            "audit_trail": [
                {
                    "action": "created",
                    "status": "PENDING",
                    "by_user_id": inf_user_id,
                    "by_role": "influencer",
                    "direction": "INFLUENCER_TO_BUSINESS",
                    "proposed_budget": budget,
                    "note": "Collaboration pitch sent to business.",
                    "timestamp": to_iso(now),
                }
            ],
            "created_at": now,
            "updated_at": now,
        }

        res = await database["hiring_requests"].insert_one(hr_doc)
        hr_doc["_id"] = res.inserted_id
        hr_id = str(res.inserted_id)
        await database["hiring_requests"].update_one(
            {"_id": res.inserted_id},
            {"$set": {"hiring_request_id": hr_id, "request_id": hr_id}},
        )
        hr_doc["hiring_request_id"] = hr_id
        hr_doc["request_id"] = hr_id

        await cls._emit_collaboration_notifications(
            hr_doc=hr_doc,
            event_label="created",
            inf_title=f"Collaboration Request Sent to {biz_name}",
            inf_msg=f"Your collaboration request for '{campaign_title}' was sent to {biz_name}.",
            biz_title=f"New Collaboration Request from {inf_name or inf_username}",
            biz_msg=f"{inf_name or inf_username} pitched '{campaign_title}' (Proposed Budget: ₹{budget:,.0f}).",
            db=database,
        )

        formatted = await cls.format_collaboration_request(hr_doc, viewer_user_id=inf_user_id, viewer_role="influencer", db=database)
        await cls._broadcast_ws_event([biz_owner_id, inf_user_id], "collaboration_request_created", formatted)
        return formatted

    @staticmethod
    def _infer_direction(doc: Dict[str, Any]) -> str:
        raw_dir = str(doc.get("direction") or "").upper().strip()
        if raw_dir in {"BUSINESS_TO_INFLUENCER", "INFLUENCER_TO_BUSINESS"}:
            return raw_dir
        if str(doc.get("initiated_by") or "").lower().strip() == "influencer":
            return "INFLUENCER_TO_BUSINESS"
        return "BUSINESS_TO_INFLUENCER"

    @classmethod
    async def list_collaboration_requests(
        cls,
        user_id: str,
        user_role: str,
        status_filter: Optional[str] = None,
        search: Optional[str] = None,
        box: Optional[str] = None,
        direction_filter: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        page = max(1, int(page))
        limit = max(1, min(50, int(limit)))

        norm_role = (user_role or "").lower()
        if norm_role in {"businessman", "business", "merchant", "brand"}:
            biz = await cls._find_business_for_owner(user_id, database)
            or_filters: List[Dict[str, Any]] = [
                {"hirer_id": str(user_id)},
                {"initiator_user_id": str(user_id)},
                {"recipient_user_id": str(user_id)},
            ]
            if biz:
                or_filters.append({"business_id": str(biz["_id"])})
            query: Dict[str, Any] = {"$or": or_filters}
            viewer_role = "business"
        elif norm_role in {"influencer", "creator"}:
            prof = await database["influencer_profiles"].find_one({"user_id": str(user_id)})
            or_filters = [
                {"influencer_user_id": str(user_id)},
                {"influencer_id": str(user_id)},
                {"initiator_user_id": str(user_id)},
                {"recipient_user_id": str(user_id)},
            ]
            if prof:
                or_filters.append({"influencer_id": str(prof["_id"])})
            query = {"$or": or_filters}
            viewer_role = "influencer"
        else:
            query = {}
            viewer_role = "admin"

        docs = await database["hiring_requests"].find(query).sort("created_at", -1).to_list(length=500)

        target_status = normalize_collab_status(status_filter) if status_filter and status_filter.upper() != "ALL" else None
        norm_box = (box or "").strip().lower()
        norm_dir = (direction_filter or "").strip().upper()
        search_q = (search or "").strip().lower()

        formatted: List[Dict[str, Any]] = []
        for doc in docs:
            st = normalize_collab_status(doc.get("status"))
            if target_status and st != target_status:
                continue
            doc_dir = cls._infer_direction(doc)
            if norm_dir in {"BUSINESS_TO_INFLUENCER", "INFLUENCER_TO_BUSINESS"} and doc_dir != norm_dir:
                continue
            if norm_box == "incoming":
                if viewer_role == "business" and doc_dir != "INFLUENCER_TO_BUSINESS":
                    continue
                if viewer_role == "influencer" and doc_dir != "BUSINESS_TO_INFLUENCER":
                    continue
            elif norm_box == "sent":
                if viewer_role == "business" and doc_dir != "BUSINESS_TO_INFLUENCER":
                    continue
                if viewer_role == "influencer" and doc_dir != "INFLUENCER_TO_BUSINESS":
                    continue

            item = await cls.format_collaboration_request(doc, viewer_user_id=str(user_id), viewer_role=viewer_role, db=database)
            if search_q:
                hay = " ".join(
                    [
                        item.get("campaign_title", ""),
                        item.get("business_name", ""),
                        item.get("influencer_name", ""),
                        item.get("influencer_username", ""),
                    ]
                ).lower()
                if search_q not in hay:
                    continue
            formatted.append(item)

        total = len(formatted)
        total_pages = max(1, math.ceil(total / limit))
        start = (page - 1) * limit
        paged = formatted[start : start + limit]

        return {
            "items": paged,
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "total_pages": total_pages,
                "has_more": (start + limit) < total,
            },
        }

    @classmethod
    async def get_collaboration_request_detail(
        cls,
        request_id: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        hr, viewer_role = await cls._authorize_participant(request_id, user_id, user_role, database)
        return await cls.format_collaboration_request(hr, viewer_user_id=user_id, viewer_role=viewer_role, db=database)

    @classmethod
    async def respond_as_influencer(
        cls,
        request_id: str,
        user_id: str,
        payload_data: Dict[str, Any],
        db: Any = None,
    ) -> Dict[str, Any]:
        action = str(payload_data.get("action") or "").strip().lower()
        mapping = {
            "accept": "ACCEPTED",
            "decline": "DECLINED",
            "reject": "DECLINED",
            "negotiate": "NEGOTIATION",
            "counter": "NEGOTIATION",
            "counterproposal": "NEGOTIATION",
            "cancel": "CANCELLED",
        }
        if action not in mapping:
            raise HTTPException(
                status_code=400,
                detail="Invalid influencer action. Must be accept, decline, negotiate, or cancel.",
            )
        return await cls.transition_status(
            request_id=request_id,
            actor_user_id=user_id,
            actor_role="influencer",
            target_status=mapping[action],
            proposed_budget=payload_data.get("proposed_budget"),
            proposed_terms=payload_data.get("proposed_terms"),
            proposed_deliverables=payload_data.get("proposed_deliverables"),
            proposed_timeline=payload_data.get("proposed_timeline"),
            note=payload_data.get("note"),
            db=db,
        )

    @classmethod
    async def respond_as_business(
        cls,
        request_id: str,
        user_id: str,
        payload_data: Dict[str, Any],
        db: Any = None,
    ) -> Dict[str, Any]:
        action = str(payload_data.get("action") or "").strip().lower()
        mapping = {
            "accept": "ACCEPTED",
            "decline": "DECLINED",
            "reject": "DECLINED",
            "negotiate": "NEGOTIATION",
            "counter": "NEGOTIATION",
            "cancel": "CANCELLED",
            "start": "IN_PROGRESS",
            "in_progress": "IN_PROGRESS",
            "complete": "COMPLETED",
            "completed": "COMPLETED",
        }
        if action not in mapping:
            raise HTTPException(
                status_code=400,
                detail="Invalid business action. Must be accept, decline, negotiate, cancel, start, or complete.",
            )
        return await cls.transition_status(
            request_id=request_id,
            actor_user_id=user_id,
            actor_role="businessman",
            target_status=mapping[action],
            proposed_budget=payload_data.get("proposed_budget"),
            proposed_terms=payload_data.get("proposed_terms"),
            proposed_deliverables=payload_data.get("proposed_deliverables"),
            proposed_timeline=payload_data.get("proposed_timeline"),
            note=payload_data.get("note"),
            db=db,
        )

    @classmethod
    async def transition_status(
        cls,
        request_id: str,
        actor_user_id: str,
        actor_role: str,
        target_status: str,
        proposed_budget: Optional[float] = None,
        proposed_terms: Optional[str] = None,
        proposed_deliverables: Optional[List[str]] = None,
        proposed_timeline: Optional[str] = None,
        note: Optional[str] = None,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        hr, participant_role = await cls._authorize_participant(request_id, actor_user_id, actor_role, database)

        current_status = normalize_collab_status(hr.get("status"))
        next_status = normalize_collab_status(target_status)

        if target_status.upper() not in ALLOWED_TRANSITIONS:
            raise HTTPException(status_code=400, detail=f"Unsupported target status: {target_status}")

        if current_status in TERMINAL_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot change status of a {current_status} collaboration request.",
            )

        if next_status not in ALLOWED_TRANSITIONS.get(current_status, set()):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid transition from {current_status} to {next_status}.",
            )

        # Direction- & role-based transition permissions
        doc_dir = cls._infer_direction(hr)
        awaiting = str(hr.get("awaiting_response_from") or ("business" if doc_dir == "INFLUENCER_TO_BUSINESS" else "influencer"))
        if participant_role == "influencer":
            if current_status == "PENDING":
                if doc_dir == "INFLUENCER_TO_BUSINESS":
                    if next_status != "CANCELLED":
                        raise HTTPException(status_code=403, detail="Initiator can only cancel a PENDING request while awaiting business response.")
                else:
                    if next_status not in {"ACCEPTED", "DECLINED", "NEGOTIATION"}:
                        raise HTTPException(status_code=403, detail=f"Influencer cannot transition incoming request to {next_status}.")
            elif current_status == "NEGOTIATION":
                if next_status not in {"ACCEPTED", "DECLINED", "NEGOTIATION", "CANCELLED"}:
                    raise HTTPException(status_code=403, detail=f"Influencer cannot transition request to {next_status}.")
                if next_status in {"ACCEPTED", "DECLINED"} and awaiting != "influencer":
                    raise HTTPException(status_code=400, detail="Waiting for business response to the latest proposal.")
            elif current_status == "ACCEPTED" and next_status != "IN_PROGRESS":
                raise HTTPException(status_code=403, detail=f"Influencer cannot transition ACCEPTED request to {next_status}.")
            elif current_status == "IN_PROGRESS":
                raise HTTPException(status_code=403, detail="Only business or admin can mark collaboration COMPLETED or CANCELLED.")
        elif participant_role == "business":
            if current_status == "PENDING":
                if doc_dir == "BUSINESS_TO_INFLUENCER":
                    if next_status != "CANCELLED":
                        raise HTTPException(status_code=403, detail="Business can only cancel a PENDING request while awaiting influencer response.")
                else:
                    if next_status not in {"ACCEPTED", "DECLINED", "NEGOTIATION"}:
                        raise HTTPException(status_code=403, detail=f"Business cannot transition incoming request to {next_status}.")
            elif current_status == "NEGOTIATION":
                if next_status in {"ACCEPTED", "DECLINED"} and awaiting != "business":
                    raise HTTPException(status_code=400, detail="Waiting for influencer response to your latest counterproposal.")

        now = utc_now()
        clean_note = sanitize_text(note, 1500)
        clean_terms = sanitize_text(proposed_terms, 2000)
        new_revision = int(hr.get("revision") or 1) + 1
        negotiation_round = int(hr.get("negotiation_round") or 0)
        updates: Dict[str, Any] = {
            "status": next_status,
            "revision": new_revision,
            "updated_at": now,
        }

        agreed_budget = float(hr.get("agreed_budget") or hr.get("proposed_budget") or hr.get("proposed_compensation") or 0.0)
        if next_status == "NEGOTIATION":
            if proposed_budget is None and not clean_terms and not proposed_deliverables and not proposed_timeline and not clean_note:
                raise HTTPException(
                    status_code=400,
                    detail="Negotiation requires proposed_budget, proposed_terms, deliverables, timeline, or note.",
                )
            negotiation_round += 1
            counter_budget = round(safe_float(proposed_budget, agreed_budget), 2) if proposed_budget is not None else agreed_budget
            counter_deliv = sanitize_string_list(proposed_deliverables, max_items=20, max_item_len=160) if proposed_deliverables else hr.get("deliverables", [])
            counter_timeline = sanitize_text(proposed_timeline, 200) or hr.get("expected_timeline")
            awaiting_next = "business" if participant_role == "influencer" else "influencer"

            proposal_entry = {
                "round": negotiation_round,
                "by_user_id": actor_user_id,
                "by_role": participant_role,
                "proposed_budget": counter_budget,
                "proposed_terms": clean_terms,
                "deliverables": counter_deliv,
                "expected_timeline": counter_timeline,
                "note": clean_note,
                "timestamp": to_iso(now),
            }
            updates["awaiting_response_from"] = awaiting_next
            updates["negotiation_round"] = negotiation_round
            updates["counterproposal"] = proposal_entry
            updates["proposed_budget"] = counter_budget
            updates["proposed_compensation"] = counter_budget
            updates["agreed_budget"] = counter_budget
            if counter_deliv:
                updates["deliverables"] = counter_deliv
            if counter_timeline:
                updates["expected_timeline"] = counter_timeline

            neg_history = list(hr.get("negotiation_history") or [])
            neg_history.append(proposal_entry)
            updates["negotiation_history"] = neg_history

        elif next_status == "ACCEPTED":
            if proposed_budget is not None:
                agreed_budget = round(safe_float(proposed_budget, agreed_budget), 2)
            elif isinstance(hr.get("counterproposal"), dict) and hr["counterproposal"].get("proposed_budget") is not None:
                agreed_budget = round(safe_float(hr["counterproposal"]["proposed_budget"], agreed_budget), 2)
            updates["agreed_budget"] = agreed_budget
            updates["proposed_compensation"] = agreed_budget
            updates["awaiting_response_from"] = None
            updates["accepted_at"] = now
            updates["chat_active"] = True

        elif next_status == "DECLINED":
            updates["awaiting_response_from"] = None
            updates["declined_at"] = now
            updates["rejection_reason"] = clean_note

        elif next_status == "CANCELLED":
            updates["awaiting_response_from"] = None
            updates["cancelled_at"] = now
            updates["cancellation_reason"] = clean_note

        elif next_status == "IN_PROGRESS":
            updates["started_at"] = hr.get("started_at") or now
            updates["chat_active"] = True

        elif next_status == "COMPLETED":
            updates["completed_at"] = now
            updates["chat_active"] = True

        if participant_role == "influencer":
            updates["influencer_response"] = {
                "action": next_status,
                "note": clean_note or clean_terms,
                "proposed_budget": updates.get("agreed_budget", agreed_budget),
                "responded_at": to_iso(now),
            }

        audit_entry = {
            "action": f"status_{next_status.lower()}",
            "from_status": current_status,
            "status": next_status,
            "by_user_id": actor_user_id,
            "by_role": participant_role,
            "agreed_budget": updates.get("agreed_budget", agreed_budget),
            "note": clean_note or clean_terms,
            "timestamp": to_iso(now),
        }
        audit_trail = list(hr.get("audit_trail") or [])
        audit_trail.append(audit_entry)
        updates["audit_trail"] = audit_trail

        # Record structured activity_history event
        ev_map = {
            "ACCEPTED": ("collaboration_accepted", "Collaboration Accepted"),
            "IN_PROGRESS": ("campaign_started", "Campaign Started"),
            "COMPLETED": ("campaign_completed", "Campaign Completed"),
            "CANCELLED": ("campaign_cancelled", "Campaign Cancelled"),
            "NEGOTIATION": ("negotiation_submitted", "Negotiation Counterproposal Sent"),
            "DECLINED": ("collaboration_declined", "Collaboration Declined"),
        }
        ev_type, ev_title = ev_map.get(next_status, ("status_updated", f"Status Updated: {next_status}"))
        activity_entry = {
            "id": str(ObjectId()),
            "event_type": ev_type,
            "actor_id": str(actor_user_id),
            "actor_role": participant_role,
            "actor_name": participant_role.title(),
            "title": ev_title,
            "description": clean_note or clean_terms or f"Status transitioned from {current_status} to {next_status}.",
            "timestamp": to_iso(now),
            "meta": {"from_status": current_status, "status": next_status, "agreed_budget": updates.get("agreed_budget", agreed_budget)},
        }
        act_history = list(hr.get("activity_history") or [])
        act_history.append(activity_entry)
        updates["activity_history"] = act_history

        await database["hiring_requests"].update_one({"_id": hr["_id"]}, {"$set": updates})
        updated_hr = await database["hiring_requests"].find_one({"_id": hr["_id"]})

        # Notifications + activity context
        camp_title = updated_hr.get("campaign_title") or updated_hr.get("campaign_name") or "Collaboration"
        biz_name = updated_hr.get("business_name") or "Business"
        inf_name = updated_hr.get("influencer_name") or updated_hr.get("influencer_username") or "Creator"
        final_budget = float(
            updated_hr.get("agreed_budget")
            or updated_hr.get("proposed_budget")
            or updated_hr.get("proposed_compensation")
            or 0.0
        )

        # Sync shared record in db["collaborations"] & auto-create single chat conversation upon acceptance
        if next_status in {"ACCEPTED", "IN_PROGRESS", "COMPLETED", "CANCELLED"}:
            await cls._sync_shared_collaboration(updated_hr, database)
            updated_hr = await database["hiring_requests"].find_one({"_id": hr["_id"]})

        if next_status in {"ACCEPTED", "IN_PROGRESS"}:
            accept_chat_msg: Optional[str] = None
            if next_status == "ACCEPTED":
                budget_txt = f" (₹{final_budget:,.0f})" if final_budget > 0 else ""
                if participant_role == "influencer":
                    accept_chat_msg = (
                        f"Accepted '{camp_title}'{budget_txt}: {clean_note}"
                        if clean_note
                        else f"I have accepted your collaboration request for '{camp_title}'{budget_txt} and I am ready to proceed."
                    )
                else:
                    accept_chat_msg = (
                        f"Approved '{camp_title}'{budget_txt}: {clean_note}"
                        if clean_note
                        else f"Your collaboration request for '{camp_title}'{budget_txt} has been approved! Let's coordinate deliverables here."
                    )
            await cls._ensure_collaboration_conversation(
                updated_hr,
                actor_user_id,
                database,
                initial_chat_message=accept_chat_msg,
            )
            updated_hr = await database["hiring_requests"].find_one({"_id": hr["_id"]})

        if next_status == "ACCEPTED":
            try:
                from app.services.marketplace_agreement_service import MarketplaceAgreementService
                await MarketplaceAgreementService.ensure_agreement_for_request(
                    request_id=str(updated_hr["_id"]),
                    user_id=actor_user_id,
                    user_role=participant_role,
                    db=database,
                )
                updated_hr = await database["hiring_requests"].find_one({"_id": hr["_id"]})
            except Exception as exc:
                logger.warning("Auto-agreement generation skipped for %s: %s", hr["_id"], exc)

        if next_status == "ACCEPTED":
            inf_notif_title = f"Collaboration Accepted: {camp_title}"
            inf_notif_msg = f"Collaboration with {biz_name} is accepted. Chat & agreement are now unlocked."
            biz_notif_title = f"{inf_name} Accepted: {camp_title}"
            biz_notif_msg = (
                f"{inf_name} accepted your collaboration request for '{camp_title}'"
                f"{f' (₹{final_budget:,.0f})' if final_budget > 0 else ''}. Chat & agreement are unlocked."
            )
        else:
            inf_notif_title = f"Collaboration {next_status.replace('_', ' ').title()}: {camp_title}"
            inf_notif_msg = f"Request with {biz_name} is now {next_status.replace('_', ' ')}."
            biz_notif_title = f"Collaboration {next_status.replace('_', ' ').title()}: {camp_title}"
            biz_notif_msg = f"Request with {inf_name} updated to {next_status.replace('_', ' ')}."

        await cls._emit_collaboration_notifications(
            hr_doc=updated_hr,
            event_label=next_status.lower(),
            inf_title=inf_notif_title,
            inf_msg=inf_notif_msg,
            biz_title=biz_notif_title,
            biz_msg=biz_notif_msg,
            db=database,
        )

        formatted = await cls.format_collaboration_request(
            updated_hr,
            viewer_user_id=actor_user_id,
            viewer_role=participant_role,
            db=database,
        )
        await cls._broadcast_ws_event(
            [str(updated_hr.get("influencer_user_id") or ""), str(updated_hr.get("hirer_id") or "")],
            "collaboration_status_updated",
            formatted,
        )
        return formatted

    @classmethod
    async def _authorize_participant(
        cls,
        request_id: str,
        user_id: str,
        user_role: str,
        database: Any,
    ) -> Tuple[Dict[str, Any], str]:
        from app.services.marketplace_agreement_service import MarketplaceAgreementService

        hr = await MarketplaceAgreementService.find_hiring_request(request_id, database)
        if not hr:
            oid = validate_object_id(request_id, "collaboration_id")
            hr = await database["hiring_requests"].find_one({"_id": oid})
        if not hr:
            raise HTTPException(status_code=404, detail="Collaboration request not found")

        uid_str = str(user_id)
        is_influencer = uid_str in {str(hr.get("influencer_user_id") or ""), str(hr.get("influencer_id") or "")}
        if not is_influencer:
            inf_prof = await database["influencer_profiles"].find_one({"user_id": uid_str})
            if inf_prof and str(inf_prof["_id"]) == str(hr.get("influencer_id") or ""):
                is_influencer = True

        is_business = str(hr.get("hirer_id") or "") == uid_str
        if not is_business and hr.get("business_id") and ObjectId.is_valid(str(hr["business_id"])):
            biz = await database["businesses"].find_one({"_id": ObjectId(str(hr["business_id"]))})
            if biz and cls._extract_business_owner_id(biz) == uid_str:
                is_business = True

        is_admin = (user_role or "").lower() in {"admin", "system_admin", "super_admin"}
        if not (is_influencer or is_business or is_admin):
            raise HTTPException(
                status_code=403,
                detail="You are not authorized to access or modify this collaboration.",
            )

        if is_admin and not is_influencer and not is_business:
            role_label = "admin"
        elif is_influencer and not is_business:
            role_label = "influencer"
        else:
            role_label = "business"
        return hr, role_label

    @classmethod
    async def _sync_shared_collaboration(cls, hr_doc: Dict[str, Any], database: Any) -> str:
        hr_id = str(hr_doc["_id"])
        now = utc_now()
        canonical_status = normalize_collab_status(hr_doc.get("status"))
        collab_status = _to_collab_collection_status(canonical_status)
        agreed_budget = float(hr_doc.get("agreed_budget") or hr_doc.get("proposed_budget") or hr_doc.get("proposed_compensation") or 0.0)
        inf_uid = str(hr_doc.get("influencer_user_id") or hr_doc.get("influencer_id") or "")

        set_fields = {
            "hiring_request_id": hr_id,
            "business_id": str(hr_doc.get("business_id") or ""),
            "hirer_id": str(hr_doc.get("hirer_id") or ""),
            "influencer_id": inf_uid,
            "campaign_id": str(hr_doc.get("campaign_id") or hr_id),
            "title": hr_doc.get("campaign_title") or hr_doc.get("campaign_name") or "Brand Collaboration",
            "campaign_name": hr_doc.get("campaign_title") or hr_doc.get("campaign_name") or "Brand Collaboration",
            "brand_name": hr_doc.get("business_name") or "Brand Partner",
            "agreed_price": agreed_budget,
            "payout_amount": agreed_budget,
            "deliverables": hr_doc.get("deliverables") or [],
            "status": collab_status,
            "canonical_status": canonical_status,
            "updated_at": now,
        }
        if hr_doc.get("activity_history"):
            set_fields["activity_history"] = hr_doc["activity_history"]
        if hr_doc.get("deliverable_items"):
            set_fields["deliverable_items"] = hr_doc["deliverable_items"]
        if hr_doc.get("deadline"):
            set_fields["deadline"] = hr_doc["deadline"]
        if hr_doc.get("conversation_id"):
            set_fields["conversation_id"] = str(hr_doc["conversation_id"])

        await database["collaborations"].update_one(
            {"hiring_request_id": hr_id},
            {
                "$set": set_fields,
                "$setOnInsert": {
                    "application_id": hr_id,
                    "start_date": now,
                    "created_at": now,
                },
            },
            upsert=True,
        )
        collab_doc = await database["collaborations"].find_one({"hiring_request_id": hr_id})
        collab_id = str(collab_doc["_id"])
        if hr_doc.get("collaboration_id") != collab_id:
            await database["hiring_requests"].update_one(
                {"_id": hr_doc["_id"]},
                {"$set": {"collaboration_id": collab_id}},
            )
        return collab_id

    @classmethod
    async def _ensure_collaboration_conversation(
        cls,
        hr_doc: Dict[str, Any],
        actor_user_id: str,
        database: Any,
        initial_chat_message: Optional[str] = None,
    ) -> str:
        hr_id = str(hr_doc["_id"])
        b_uid = str(hr_doc.get("hirer_id") or "")
        if not b_uid and hr_doc.get("business_id") and ObjectId.is_valid(str(hr_doc["business_id"])):
            biz = await database["businesses"].find_one({"_id": ObjectId(str(hr_doc["business_id"]))})
            if biz:
                b_uid = cls._extract_business_owner_id(biz)
        c_uid = str(hr_doc.get("influencer_user_id") or hr_doc.get("influencer_id") or "")

        conv_id: Optional[str] = None
        existing_cid = hr_doc.get("conversation_id")
        if existing_cid and ObjectId.is_valid(str(existing_cid)):
            conv = await database["conversations"].find_one({"_id": ObjectId(str(existing_cid))})
            if conv:
                conv_id = str(conv["_id"])

        if not conv_id:
            collab_key = str(hr_doc.get("collaboration_id") or hr_id)
            existing_conv = await database["conversations"].find_one(
                {"collaboration_id": {"$in": [hr_id, collab_key]}}
            )
            if existing_conv:
                conv_id = str(existing_conv["_id"])

        if not conv_id:
            camp_title = hr_doc.get("campaign_title") or hr_doc.get("campaign_name") or "Brand Collaboration"
            fallback_intro = None if initial_chat_message else f"Collaboration '{camp_title}' confirmed! Use this space to coordinate deliverables and timelines."
            conv = await ChatService.get_or_create_conversation(
                current_user_id=actor_user_id if actor_user_id in {b_uid, c_uid} else b_uid,
                business_user_id=b_uid,
                creator_user_id=c_uid,
                collaboration_id=hr_id,
                campaign_id=str(hr_doc.get("campaign_id") or hr_id),
                initial_message=fallback_intro,
            )
            conv_id = str(conv["_id"])

        await database["hiring_requests"].update_one(
            {"_id": hr_doc["_id"]},
            {"$set": {"conversation_id": conv_id, "chat_active": True}},
        )
        await database["collaborations"].update_one(
            {"hiring_request_id": hr_id},
            {"$set": {"conversation_id": conv_id}},
        )

        # Deliver guaranteed real chat message (persists in MongoDB, updates unread counts, broadcasts over WS)
        if initial_chat_message and conv_id and actor_user_id in {b_uid, c_uid}:
            try:
                await ChatService.send_message(
                    conversation_id=conv_id,
                    sender_id=actor_user_id,
                    text=initial_chat_message,
                    message_type="text",
                )
            except Exception as msg_err:
                logger.warning("Failed to dispatch acceptance chat message for %s: %s", hr_id, msg_err)

        return conv_id

    @classmethod
    async def _emit_collaboration_notifications(
        cls,
        hr_doc: Dict[str, Any],
        event_label: str,
        inf_title: str,
        inf_msg: str,
        biz_title: str,
        biz_msg: str,
        db: Any,
    ) -> None:
        hr_id = str(hr_doc["_id"])
        rev = int(hr_doc.get("revision") or 1)
        st = normalize_collab_status(hr_doc.get("status"))
        inf_uid = str(hr_doc.get("influencer_user_id") or hr_doc.get("influencer_id") or "")
        biz_uid = str(hr_doc.get("hirer_id") or "")
        meta = {
            "hiring_request_id": hr_id,
            "collaboration_id": str(hr_doc.get("collaboration_id") or hr_id),
            "status": st,
            "revision": rev,
            "event": event_label,
        }

        if inf_uid:
            await InfluencerDashboardService.create_notification_idempotent(
                user_id=inf_uid,
                notif_type=f"collaboration_{event_label}",
                title=inf_title,
                message=inf_msg,
                dedupe_key=f"hr:{hr_id}:rev:{rev}:inf",
                action_url=f"/influencer/collaborations?id={hr_id}",
                meta=meta,
                db=db,
            )
            await InfluencerDashboardService.record_activity(
                user_id=inf_uid,
                activity_type="collaboration_status_changed",
                title=inf_title,
                description=inf_msg,
                meta=meta,
                dedupe_key=f"act:hr:{hr_id}:rev:{rev}:inf",
                db=db,
            )

        if biz_uid:
            await InfluencerDashboardService.create_notification_idempotent(
                user_id=biz_uid,
                notif_type=f"collaboration_{event_label}",
                title=biz_title,
                message=biz_msg,
                dedupe_key=f"hr:{hr_id}:rev:{rev}:biz",
                action_url=f"/influencers?tab=collaborations&reqId={hr_id}",
                meta=meta,
                db=db,
            )

    @classmethod
    async def format_collaboration_request(
        cls,
        hr_doc: Dict[str, Any],
        viewer_user_id: str,
        viewer_role: str,
        db: Any,
    ) -> Dict[str, Any]:
        hr_id = str(hr_doc["_id"])
        st = normalize_collab_status(hr_doc.get("status"))
        doc_dir = cls._infer_direction(hr_doc)

        biz_id = str(hr_doc.get("business_id") or "")
        hirer_id = str(hr_doc.get("hirer_id") or "")
        biz_raw = None
        kit = None
        if biz_id or hirer_id:
            biz_raw, kit, _ = await cls._resolve_business_and_kit(biz_id or hirer_id, db)

        stored_biz_name = str(hr_doc.get("business_name") or "").strip()
        if stored_biz_name.lower() in {"unknown business", "unknown", "my business"}:
            stored_biz_name = ""

        resolved_biz_name = (
            (kit.get("business_name") if kit else None)
            or (biz_raw.get("business_name") if biz_raw else None)
            or (biz_raw.get("name") if biz_raw else None)
            or stored_biz_name
        )
        if not resolved_biz_name:
            logger.warning("Data integrity: missing business profile for hiring_request %s (business_id=%s, hirer_id=%s)", hr_id, biz_id, hirer_id)
            resolved_biz_name = "Unavailable Business"

        owner_uid = cls._extract_business_owner_id(biz_raw) if biz_raw else hirer_id
        owner_avatar = None
        if owner_uid and ObjectId.is_valid(owner_uid):
            owner_user = await db["users"].find_one({"_id": ObjectId(owner_uid)}, {"profile_image": 1, "profileImageUrl": 1, "avatar": 1})
            if owner_user:
                owner_avatar = owner_user.get("profile_image") or owner_user.get("profileImageUrl") or owner_user.get("avatar")

        biz_info = {
            "id": str(biz_raw["_id"]) if biz_raw else biz_id,
            "owner_id": owner_uid,
            "business_name": resolved_biz_name,
            "category": normalize_business_category(
                (kit.get("business_category") if kit else None)
                or (biz_raw.get("category") if biz_raw else None)
                or hr_doc.get("business_category")
                or ""
            ),
            "logo_url": (
                (kit.get("logo_url") if kit else None)
                or (biz_raw.get("logo_url") if biz_raw else None)
                or (biz_raw.get("logo") if biz_raw else None)
                or (biz_raw.get("profile_image") if biz_raw else None)
                or hr_doc.get("business_logo")
                or owner_avatar
            ),
            "location": (
                (biz_raw.get("location") if biz_raw else None)
                or (biz_raw.get("city") if biz_raw else None)
                or hr_doc.get("business_location")
                or "India"
            ),
            "is_verified": bool((biz_raw.get("is_verified") or biz_raw.get("verified")) if biz_raw else False),
        }

        inf_uid = str(hr_doc.get("influencer_user_id") or hr_doc.get("influencer_id") or "")
        inf_prof = await cls._find_influencer_profile(inf_uid, db)
        inf_info = {
            "id": str(inf_prof["_id"]) if inf_prof else str(hr_doc.get("influencer_id") or inf_uid),
            "user_id": str(inf_prof.get("user_id") or inf_uid) if inf_prof else inf_uid,
            "full_name": hr_doc.get("influencer_name") or "",
            "username": (hr_doc.get("influencer_username") or "").lstrip("@"),
            "profile_image": None,
            "niches": [],
            "location": "",
            "verification_status": str(inf_prof.get("verification_status") or "UNVERIFIED").upper() if inf_prof else "UNVERIFIED",
        }
        if inf_prof:
            inf_info["full_name"] = inf_prof.get("full_name") or inf_prof.get("fullName") or inf_info["full_name"]
            inf_info["username"] = (inf_prof.get("username") or inf_info["username"]).lstrip("@")
            inf_info["profile_image"] = inf_prof.get("profile_image") or inf_prof.get("profileImageUrl")
            inf_info["niches"] = sanitize_string_list(inf_prof.get("niches"), max_items=10)
            inf_info["location"] = inf_prof.get("location") or ""
        if not inf_info["full_name"]:
            inf_info["full_name"] = inf_info["username"] or "Creator"

        # Determine contextual allowed actions for viewer (direction-aware)
        default_awaiting = "business" if doc_dir == "INFLUENCER_TO_BUSINESS" else "influencer"
        awaiting = str(hr_doc.get("awaiting_response_from") or default_awaiting)
        allowed_actions: List[str] = []
        if viewer_role == "influencer":
            if st == "PENDING":
                allowed_actions = ["cancel"] if doc_dir == "INFLUENCER_TO_BUSINESS" else ["accept", "decline", "negotiate"]
            elif st == "NEGOTIATION":
                allowed_actions = ["accept", "decline", "negotiate", "cancel"] if awaiting == "influencer" else ["decline", "negotiate", "cancel"]
            elif st == "ACCEPTED":
                allowed_actions = ["in_progress"]
        elif viewer_role == "business":
            if st == "PENDING":
                allowed_actions = ["accept", "decline", "negotiate"] if doc_dir == "INFLUENCER_TO_BUSINESS" else ["cancel"]
            elif st == "NEGOTIATION":
                allowed_actions = ["accept", "decline", "negotiate", "cancel"] if awaiting == "business" else ["negotiate", "cancel"]
            elif st == "ACCEPTED":
                allowed_actions = ["in_progress", "cancel"]
            elif st == "IN_PROGRESS":
                allowed_actions = ["completed", "cancel"]

        initiator_uid = str(hr_doc.get("initiator_user_id") or (inf_uid if doc_dir == "INFLUENCER_TO_BUSINESS" else hirer_id))
        initiator_role = str(hr_doc.get("initiator_role") or ("influencer" if doc_dir == "INFLUENCER_TO_BUSINESS" else "business"))
        recipient_uid = str(hr_doc.get("recipient_user_id") or (hirer_id if doc_dir == "INFLUENCER_TO_BUSINESS" else inf_uid))
        recipient_role = str(hr_doc.get("recipient_role") or ("business" if doc_dir == "INFLUENCER_TO_BUSINESS" else "influencer"))

        hr_key = str(hr_doc.get("hiring_request_id") or hr_id)
        ag_doc = await db["marketplace_agreements"].find_one(
            {"hiring_request_id": {"$in": list({hr_key, hr_id})}}
        )
        comp_amount = float(
            hr_doc.get("proposed_compensation")
            or hr_doc.get("agreed_budget")
            or hr_doc.get("proposed_budget")
            or 0.0
        )
        ag_sigs = (ag_doc.get("signatures") or {}) if ag_doc else {}
        hirer_sig_info = ag_sigs.get("hirer") or {}
        inf_sig_info = ag_sigs.get("influencer") or {}

        return {
            "id": hr_id,
            "request_id": str(hr_doc.get("request_id") or hr_key),
            "hiring_request_id": hr_key,
            "collaboration_id": str(hr_doc.get("collaboration_id") or hr_id),
            "direction": doc_dir,
            "initiator_user_id": initiator_uid,
            "initiator_role": initiator_role,
            "recipient_user_id": recipient_uid,
            "recipient_role": recipient_role,
            "business_id": biz_info["id"] or biz_id,
            "hirer_id": hirer_id,
            "hirer_name": hr_doc.get("hirer_name") or biz_info["business_name"],
            "hirer_email": hr_doc.get("hirer_email") or "",
            "business_name": biz_info["business_name"],
            "business_logo": biz_info["logo_url"],
            "business_category": biz_info["category"],
            "business_location": biz_info["location"],
            "business_verified": biz_info["is_verified"],
            "business": biz_info,
            "influencer_id": str(hr_doc.get("influencer_id") or inf_uid),
            "influencer_user_id": inf_info["user_id"],
            "influencer_name": inf_info["full_name"],
            "influencer_username": inf_info["username"],
            "influencer_avatar": inf_info["profile_image"],
            "influencer": inf_info,
            "campaign_id": hr_doc.get("campaign_id"),
            "campaign_title": hr_doc.get("campaign_title") or hr_doc.get("campaign_name") or "",
            "campaign_name": hr_doc.get("campaign_title") or hr_doc.get("campaign_name") or "",
            "campaign_description": hr_doc.get("campaign_description") or hr_doc.get("campaign_objectives") or "",
            "campaign_objectives": hr_doc.get("campaign_objectives") or hr_doc.get("campaign_description") or "",
            "product_or_service": hr_doc.get("product_or_service") or "Influencer Marketing & Promotion",
            "collaboration_type": hr_doc.get("collaboration_type"),
            "deliverables": hr_doc.get("deliverables") or [],
            "social_platform": (hr_doc.get("platforms") or [hr_doc.get("social_platform") or "Instagram"])[0],
            "platforms": hr_doc.get("platforms") or ([hr_doc["social_platform"]] if hr_doc.get("social_platform") else ["Instagram"]),
            "proposed_budget": comp_amount,
            "proposed_compensation": comp_amount,
            "agreed_budget": comp_amount,
            "platform_fee": float(hr_doc.get("platform_fee") or 200.0),
            "platform_fee_tax": float(hr_doc.get("platform_fee_tax") or 36.0),
            "total_platform_fee": float(hr_doc.get("total_platform_fee") or 236.0),
            "total_payable": float(hr_doc.get("total_payable") or (comp_amount + 236.0)),
            "currency": hr_doc.get("currency") or "INR",
            "expected_timeline": hr_doc.get("expected_timeline"),
            "start_date": hr_doc.get("start_date") or hr_doc.get("proposed_start_date"),
            "end_date": hr_doc.get("end_date") or hr_doc.get("proposed_end_date"),
            "proposed_start_date": hr_doc.get("proposed_start_date") or hr_doc.get("start_date"),
            "proposed_end_date": hr_doc.get("proposed_end_date") or hr_doc.get("end_date"),
            "additional_requirements": hr_doc.get("additional_requirements") or hr_doc.get("additional_notes") or hr_doc.get("special_instructions"),
            "additional_notes": hr_doc.get("additional_notes") or hr_doc.get("additional_requirements") or hr_doc.get("special_instructions"),
            "revision_requirements": hr_doc.get("revision_requirements") or "Up to 2 creative revisions included (5-day acceptance policy).",
            "special_instructions": hr_doc.get("special_instructions") or hr_doc.get("additional_notes"),
            "status": st,
            "fee_paid": bool(hr_doc.get("fee_paid") or hr_doc.get("hire_fee_paid")),
            "hire_fee_paid": bool(hr_doc.get("hire_fee_paid") or hr_doc.get("fee_paid")),
            "payment_id": hr_doc.get("payment_id"),
            "order_id": hr_doc.get("order_id"),
            "payment_status": hr_doc.get("payment_status"),
            "wallet_disbursed": bool(hr_doc.get("wallet_disbursed")),
            "agreement_number": (ag_doc.get("agreement_number") if ag_doc else None) or hr_doc.get("agreement_number"),
            "agreement_version": (ag_doc.get("version") if ag_doc else None) or hr_doc.get("agreement_version") or "1.0",
            "agreement_status": (ag_doc.get("status") if ag_doc else None) or hr_doc.get("agreement_status"),
            "hirer_signed": bool(hirer_sig_info.get("signed") or hr_doc.get("hirer_signed")),
            "influencer_signed": bool(inf_sig_info.get("signed") or hr_doc.get("influencer_signed")),
            "hirer_signed_at": hirer_sig_info.get("signed_at") or hr_doc.get("hirer_signed_at"),
            "influencer_signed_at": inf_sig_info.get("signed_at") or hr_doc.get("influencer_signed_at"),
            "hirer_signature_hash": hirer_sig_info.get("signature_hash") or hr_doc.get("hirer_signature_hash"),
            "influencer_signature_hash": inf_sig_info.get("signature_hash") or hr_doc.get("influencer_signature_hash"),
            "admin_approval": (ag_doc.get("admin_approval") if ag_doc else None) or hr_doc.get("admin_approval"),
            "rejection_reason": (ag_doc.get("rejection_reason") if ag_doc else None) or hr_doc.get("rejection_reason"),
            "awaiting_response_from": awaiting if st in {"PENDING", "NEGOTIATION"} else hr_doc.get("awaiting_response_from"),
            "negotiation_round": int(hr_doc.get("negotiation_round") or 0),
            "counterproposal": hr_doc.get("counterproposal"),
            "negotiation_history": hr_doc.get("negotiation_history") or [],
            "influencer_response": hr_doc.get("influencer_response"),
            "allowed_actions": allowed_actions,
            "chat_active": st in CHAT_ENABLED_STATUSES or bool(hr_doc.get("chat_active")),
            "conversation_id": hr_doc.get("conversation_id"),
            "audit_trail": hr_doc.get("audit_trail") or [],
            "created_at": to_iso(hr_doc.get("created_at")),
            "updated_at": to_iso(hr_doc.get("updated_at")),
        }

    # ── Live Counts & Refresh Snapshot ───────────────────────────────────────

    @classmethod
    async def create_influencer_review(
        cls,
        business_user_id: str,
        collab_id: str,
        rating: int,
        review_text: Optional[str] = None,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        if not isinstance(rating, int) or rating < 1 or rating > 5:
            raise HTTPException(status_code=400, detail="Rating must be an integer between 1 and 5.")

        hr = None
        collab_doc = None
        try:
            hr, participant_role = await cls._authorize_participant(collab_id, business_user_id, "businessman", database)
            if participant_role != "business":
                raise HTTPException(status_code=403, detail="Only the participating business can review this collaboration.")
        except HTTPException as auth_exc:
            if auth_exc.status_code != 404 or not ObjectId.is_valid(str(collab_id)):
                raise
            collab_doc = await database["collaborations"].find_one({"_id": ObjectId(str(collab_id))})
            if not collab_doc:
                raise auth_exc
            linked_hr_id = str(collab_doc.get("hiring_request_id") or "").strip()
            if linked_hr_id and ObjectId.is_valid(linked_hr_id):
                hr, participant_role = await cls._authorize_participant(linked_hr_id, business_user_id, "businessman", database)
                if participant_role != "business":
                    raise HTTPException(status_code=403, detail="Only the participating business can review this collaboration.")
            else:
                uid_str = str(business_user_id)
                is_biz = str(collab_doc.get("hirer_id") or "") == uid_str
                if not is_biz and collab_doc.get("business_id") and ObjectId.is_valid(str(collab_doc["business_id"])):
                    biz = await database["businesses"].find_one({"_id": ObjectId(str(collab_doc["business_id"]))})
                    if biz and cls._extract_business_owner_id(biz) == uid_str:
                        is_biz = True
                if not is_biz:
                    raise HTTPException(status_code=403, detail="Only the participating business can review this collaboration.")
                hr = {
                    "_id": collab_doc["_id"],
                    "status": collab_doc.get("canonical_status") or collab_doc.get("status"),
                    "influencer_user_id": collab_doc.get("influencer_id"),
                    "influencer_id": collab_doc.get("influencer_id"),
                    "business_id": collab_doc.get("business_id"),
                    "business_name": collab_doc.get("brand_name") or collab_doc.get("business_name") or "Partner Business",
                    "campaign_title": collab_doc.get("campaign_name") or collab_doc.get("title") or "Collaboration",
                }

        st = normalize_collab_status(hr.get("status"))
        if st != "COMPLETED" and str(hr.get("status") or "").strip().lower() != "completed":
            raise HTTPException(status_code=400, detail="Reviews can only be submitted after the collaboration is COMPLETED.")

        hr_id = str(hr["_id"])
        existing = await database["influencer_reviews"].find_one(
            {"collaboration_id": hr_id, "business_user_id": str(business_user_id)}
        )
        if existing:
            raise HTTPException(status_code=409, detail="You have already reviewed this collaboration.")

        inf_uid = str(hr.get("influencer_user_id") or hr.get("influencer_id") or "")
        inf_prof = await cls._find_influencer_profile(inf_uid, database)
        if not inf_prof:
            raise HTTPException(status_code=404, detail="Influencer profile not found.")

        now = utc_now()
        clean_text = sanitize_text(review_text or "", 2000)
        biz_name = hr.get("business_name") or "Partner Business"
        camp_title = hr.get("campaign_title") or hr.get("campaign_name") or "Collaboration"

        review_doc = {
            "collaboration_id": hr_id,
            "business_id": str(hr.get("business_id") or ""),
            "business_user_id": str(business_user_id),
            "business_name": biz_name,
            "influencer_user_id": str(inf_prof.get("user_id") or inf_uid),
            "influencer_id": str(inf_prof["_id"]),
            "campaign_title": camp_title,
            "rating": rating,
            "review_text": clean_text,
            "created_at": now,
        }
        res = await database["influencer_reviews"].insert_one(review_doc)
        review_doc["_id"] = res.inserted_id

        summary = await cls.list_influencer_reviews(review_doc["influencer_user_id"], db=database)
        avg_rating = summary["average_rating"]
        total_reviews = summary["total_reviews"]
        reputation_score = summary["reputation_score"]

        await database["influencer_profiles"].update_one(
            {"_id": inf_prof["_id"]},
            {
                "$set": {
                    "average_rating": avg_rating,
                    "total_reviews": total_reviews,
                    "reputation_score": reputation_score,
                    "updated_at": now,
                }
            },
        )

        await InfluencerDashboardService.create_notification_idempotent(
            user_id=review_doc["influencer_user_id"],
            notif_type="review_received",
            title=f"New {rating}-Star Review from {biz_name}",
            message=f"{biz_name} rated your work on '{camp_title}' ({rating}/5).",
            dedupe_key=f"rev:{res.inserted_id}:{review_doc['influencer_user_id']}",
            action_url="/influencer/reviews",
            meta={"collaboration_id": hr_id, "rating": rating},
            db=database,
        )

        return {
            "id": str(res.inserted_id),
            "collaboration_id": hr_id,
            "business_name": biz_name,
            "campaign_title": camp_title,
            "rating": rating,
            "review_text": clean_text,
            "created_at": to_iso(now),
            "average_rating": avg_rating,
            "total_reviews": total_reviews,
            "reputation_score": reputation_score,
        }

    @classmethod
    async def list_influencer_reviews(
        cls,
        influencer_id: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        prof = await cls._find_influencer_profile(influencer_id, database)
        inf_uid = str(prof.get("user_id") or influencer_id) if prof else str(influencer_id)
        inf_prof_id = str(prof["_id"]) if prof else ""
        id_candidates = list({cid for cid in [inf_uid, inf_prof_id, str(influencer_id)] if cid})

        docs = await database["influencer_reviews"].find(
            {"influencer_user_id": inf_uid}
        ).sort("created_at", -1).to_list(length=200)

        reviews = [
            {
                "id": str(d["_id"]),
                "collaboration_id": str(d.get("collaboration_id") or ""),
                "business_id": str(d.get("business_id") or ""),
                "business_name": d.get("business_name") or "Partner Business",
                "campaign_title": d.get("campaign_title") or "Collaboration",
                "rating": int(d.get("rating") or 0),
                "review_text": d.get("review_text") or "",
                "created_at": to_iso(d.get("created_at")),
            }
            for d in docs
        ]
        reviewed_collab_ids = {r["collaboration_id"] for r in reviews if r["collaboration_id"]}

        # Aggregate live collaboration completions & active pipeline from MongoDB
        hr_docs = await database["hiring_requests"].find({
            "$or": [
                {"influencer_user_id": {"$in": id_candidates}},
                {"influencer_id": {"$in": id_candidates}},
            ]
        }).to_list(length=200)
        collab_docs = await database["collaborations"].find(
            {"influencer_id": {"$in": id_candidates}}
        ).to_list(length=200)

        active_statuses = {
            "accepted", "in_progress", "active", "work_submitted",
            "under_review", "revision_requested", "payment_pending",
            "agreement_pending", "ready_for_signature",
        }
        seen_deals: Dict[str, Dict[str, Any]] = {}
        for h in hr_docs:
            key = str(h["_id"])
            st = str(h.get("status") or "").strip().lower()
            seen_deals[key] = {
                "id": key,
                "status": st,
                "campaign_title": h.get("campaign_title") or h.get("campaign_name") or "Collaboration",
                "business_name": h.get("business_name") or "Partner Business",
                "agreed_budget": float(h.get("agreed_budget") or h.get("proposed_budget") or h.get("proposed_compensation") or 0),
                "completed_at": to_iso(h.get("completed_at") or h.get("updated_at")),
                "reviewed": key in reviewed_collab_ids,
            }
        for c in collab_docs:
            hr_ref = str(c.get("hiring_request_id") or "").strip()
            key = hr_ref or str(c["_id"])
            st = str(c.get("canonical_status") or c.get("status") or "").strip().lower()
            if key not in seen_deals or st == "completed":
                seen_deals[key] = {
                    "id": key,
                    "status": st,
                    "campaign_title": c.get("campaign_name") or c.get("title") or "Collaboration",
                    "business_name": c.get("brand_name") or c.get("business_name") or "Partner Business",
                    "agreed_budget": float(c.get("agreed_price") or c.get("payout_amount") or 0),
                    "completed_at": to_iso(c.get("completed_at") or c.get("updated_at")),
                    "reviewed": (key in reviewed_collab_ids) or (str(c["_id"]) in reviewed_collab_ids),
                }

        completed_deals = [d for d in seen_deals.values() if d["status"] == "completed"]
        active_deals = [d for d in seen_deals.values() if d["status"] in active_statuses]
        completed_collaborations = len(completed_deals)
        active_collaborations = len(active_deals)

        # Profile completion & verified social accounts
        profile_completion = int((prof or {}).get("completion_percentage") or 0)
        social_conns_count = await database["influencer_social_connections"].count_documents(
            {"user_id": {"$in": id_candidates}, "status": "connected"}
        )
        if social_conns_count == 0 and isinstance((prof or {}).get("social_connections"), dict):
            social_conns_count = sum(
                1 for v in (prof or {}).get("social_connections", {}).values()
                if isinstance(v, dict) and v.get("connected")
            )

        total_reviews = len(reviews)
        avg_rating = round(sum(r["rating"] for r in reviews) / total_reviews, 2) if total_reviews else 0.0

        rating_points = round((avg_rating / 5.0) * 60) if total_reviews else 0
        review_volume_points = min(total_reviews, 5) * 2
        completion_points = min(completed_collaborations, 5) * 3
        profile_points = int(round((min(max(profile_completion, 0), 100) / 100) * 8)) + (7 if social_conns_count > 0 else 0)
        reputation_score = min(100, rating_points + review_volume_points + completion_points + profile_points)

        return {
            "average_rating": avg_rating,
            "total_reviews": total_reviews,
            "reputation_score": reputation_score,
            "completed_collaborations": completed_collaborations,
            "active_collaborations": active_collaborations,
            "profile_completion": profile_completion,
            "social_verified_count": int(social_conns_count),
            "completed_deals": sorted(
                completed_deals,
                key=lambda x: x.get("completed_at") or "",
                reverse=True,
            )[:10],
            "reputation_breakdown": {
                "rating_points": rating_points,
                "rating_max": 60,
                "review_volume_points": review_volume_points,
                "review_volume_max": 10,
                "completion_points": completion_points,
                "completion_max": 15,
                "profile_points": profile_points,
                "profile_max": 15,
            },
            "reviews": reviews,
        }

    @classmethod
    async def get_marketplace_counts(
        cls,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        incoming = await cls.list_collaboration_requests(user_id, user_role, box="incoming", page=1, limit=50, db=database)
        sent = await cls.list_collaboration_requests(user_id, user_role, box="sent", page=1, limit=50, db=database)
        all_reqs = await cls.list_collaboration_requests(user_id, user_role, box="all", page=1, limit=50, db=database)

        incoming_pending = sum(1 for item in incoming["items"] if item["status"] in {"PENDING", "NEGOTIATION"})
        sent_pending = sum(1 for item in sent["items"] if item["status"] in {"PENDING", "NEGOTIATION"})
        active_collabs = sum(1 for item in all_reqs["items"] if item["status"] in {"ACCEPTED", "IN_PROGRESS"})

        unread_notifications = await database["notifications"].count_documents(
            {"user_id": str(user_id), "is_read": False}
        )
        support_open = await database["support_conversations"].count_documents(
            {"user_id": str(user_id), "status": {"$in": ["open", "in_progress", "waiting_user"]}}
        )

        return {
            "incoming_requests_pending": incoming_pending,
            "incoming_requests_total": incoming["pagination"]["total"],
            "sent_requests_pending": sent_pending,
            "sent_requests_total": sent["pagination"]["total"],
            "active_collaborations": active_collabs,
            "unread_notifications": unread_notifications,
            "open_support_tickets": support_open,
            "refreshed_at": to_iso(utc_now()),
        }

    @classmethod
    async def get_refresh_snapshot(
        cls,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        counts = await cls.get_marketplace_counts(user_id, user_role, db=database)
        incoming = await cls.list_collaboration_requests(user_id, user_role, box="incoming", page=1, limit=10, db=database)
        sent = await cls.list_collaboration_requests(user_id, user_role, box="sent", page=1, limit=10, db=database)
        return {
            "counts": counts,
            "incoming_preview": incoming["items"],
            "sent_preview": sent["items"],
            "refreshed_at": counts["refreshed_at"],
        }

    # ── Collaboration Chat Helpers ───────────────────────────────────────────

    @classmethod
    async def get_collaboration_chat_room(
        cls,
        request_id: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        hr, _ = await cls._authorize_participant(request_id, user_id, user_role, database)
        st = normalize_collab_status(hr.get("status"))
        if st not in CHAT_ENABLED_STATUSES and not hr.get("chat_active"):
            raise HTTPException(
                status_code=403,
                detail="Chat becomes available only after the collaboration request is accepted.",
            )
        conv_id = await cls._ensure_collaboration_conversation(hr, user_id, database)
        conv_detail = await ChatService.get_conversation_by_id(conv_id, user_id)
        return conv_detail.model_dump()

    @classmethod
    async def list_collaboration_messages(
        cls,
        request_id: str,
        user_id: str,
        user_role: str,
        limit: int = 50,
        before_id: Optional[str] = None,
        db: Any = None,
    ) -> List[Dict[str, Any]]:
        database = db if db is not None else get_database()
        hr, _ = await cls._authorize_participant(request_id, user_id, user_role, database)
        st = normalize_collab_status(hr.get("status"))
        if st not in CHAT_ENABLED_STATUSES and not hr.get("chat_active"):
            raise HTTPException(
                status_code=403,
                detail="Chat becomes available only after the collaboration request is accepted.",
            )
        conv_id = await cls._ensure_collaboration_conversation(hr, user_id, database)
        msgs = await ChatService.list_messages(conv_id, user_id, limit=limit, before_id=before_id)
        return [m.model_dump() for m in msgs]

    @classmethod
    async def send_collaboration_message(
        cls,
        request_id: str,
        user_id: str,
        user_role: str,
        message: Optional[str],
        attachments: Optional[List[Dict[str, Any]]] = None,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        hr, _ = await cls._authorize_participant(request_id, user_id, user_role, database)
        st = normalize_collab_status(hr.get("status"))
        if st not in CHAT_ENABLED_STATUSES and not hr.get("chat_active"):
            raise HTTPException(
                status_code=403,
                detail="Chat becomes available only after the collaboration request is accepted.",
            )
        conv_id = await cls._ensure_collaboration_conversation(hr, user_id, database)
        msg_resp = await ChatService.send_message(
            conversation_id=conv_id,
            sender_id=user_id,
            text=message,
            attachments=attachments or [],
            message_type="text",
        )
        return msg_resp.model_dump()

