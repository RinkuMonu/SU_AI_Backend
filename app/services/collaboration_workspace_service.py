"""Service layer for Collaboration Management & Campaign Tracking.

Shares and synchronizes collaboration records across `hiring_requests` and
`collaborations`, manages deliverables, immutable content submission versions,
review/revision workflows, deadline validation/overdue tracking, structured
activity history timelines, and idempotent notifications.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from bson import ObjectId
from fastapi import HTTPException, UploadFile, status

from app.core.database import get_database
from app.services.influencer_dashboard_service import (
    InfluencerDashboardService,
    normalize_business_category,
    sanitize_string_list,
    sanitize_text,
    to_iso,
    utc_now,
    validate_object_id,
)
from app.services.marketplace_service import (
    ALLOWED_TRANSITIONS,
    CHAT_ENABLED_STATUSES,
    MarketplaceService,
    TERMINAL_STATUSES,
    _to_collab_collection_status,
    normalize_collab_status,
)

logger = logging.getLogger(__name__)

EDITABLE_WORKSPACE_STATUSES: Set[str] = {
    "ACCEPTED",
    "IN_PROGRESS",
    "CONTENT_PENDING",
    "SUBMITTED",
    "UNDER_REVIEW",
    "REVISION_REQUESTED",
    "APPROVED",
}

ALLOWED_UPLOAD_MIME_TYPES: Set[str] = {
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/gif",
    "video/mp4",
    "video/quicktime",
    "video/webm",
    "application/pdf",
}

ALLOWED_UPLOAD_EXTENSIONS: Set[str] = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".mp4",
    ".mov",
    ".webm",
    ".pdf",
}

MAX_UPLOAD_SIZE_BYTES = 20 * 1024 * 1024  # 20 MB


def parse_iso_datetime(raw: Optional[str], field_name: str = "date") -> Optional[datetime]:
    if raw is None or not str(raw).strip():
        return None
    s = str(raw).strip()
    try:
        # Handle YYYY-MM-DD or full ISO-8601 with/without Z
        if len(s) == 10 and s[4] == "-" and s[7] == "-":
            dt = datetime.fromisoformat(s).replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
        else:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field_name} format. Expected ISO-8601 date or timestamp (e.g. 2026-12-31 or 2026-12-31T18:00:00Z).",
        )


def validate_safe_file_url(url: str, field_name: str = "file URL") -> str:
    cleaned = sanitize_text(url, 1200)
    if not cleaned:
        raise HTTPException(status_code=400, detail=f"{field_name} cannot be empty.")
    if ".." in cleaned or "\\" in cleaned:
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}.")
    if cleaned.startswith(("http://", "https://", "/uploads/")):
        return cleaned
    raise HTTPException(
        status_code=400,
        detail=f"Invalid {field_name}. Must be an http(s) URL or uploaded file path (/uploads/...).",
    )


class CollaborationWorkspaceService:
    """Authoritative campaign workspace, deliverable, submission, deadline, and timeline service."""

    # ── Resolution & Security ────────────────────────────────────────────────

    @classmethod
    async def resolve_pair(
        cls,
        collab_or_hr_id: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], str, Any]:
        """Resolve linked (hiring_request, collaboration) pair and authorize participant."""
        database = db if db is not None else get_database()
        oid = validate_object_id(collab_or_hr_id, "collaboration_id")
        uid_str = str(user_id)

        hr_doc = await database["hiring_requests"].find_one({"_id": oid})
        collab_doc = None

        if hr_doc:
            collab_doc = await database["collaborations"].find_one({"hiring_request_id": str(hr_doc["_id"])})
            if not collab_doc and hr_doc.get("collaboration_id") and ObjectId.is_valid(str(hr_doc["collaboration_id"])):
                collab_doc = await database["collaborations"].find_one({"_id": ObjectId(str(hr_doc["collaboration_id"]))})
            if not collab_doc and normalize_collab_status(hr_doc.get("status")) in CHAT_ENABLED_STATUSES:
                await MarketplaceService._sync_shared_collaboration(hr_doc, database)
                collab_doc = await database["collaborations"].find_one({"hiring_request_id": str(hr_doc["_id"])})
                hr_doc = await database["hiring_requests"].find_one({"_id": oid})
        else:
            collab_doc = await database["collaborations"].find_one({"_id": oid})
            if collab_doc and collab_doc.get("hiring_request_id") and ObjectId.is_valid(str(collab_doc["hiring_request_id"])):
                hr_doc = await database["hiring_requests"].find_one({"_id": ObjectId(str(collab_doc["hiring_request_id"]))})

        if not hr_doc and not collab_doc:
            raise HTTPException(status_code=404, detail="Collaboration not found")

        primary = collab_doc or hr_doc
        inf_candidates = {
            str(primary.get("influencer_id") or ""),
            str((hr_doc or {}).get("influencer_user_id") or ""),
            str((hr_doc or {}).get("influencer_id") or ""),
        }
        is_influencer = uid_str in inf_candidates
        if not is_influencer:
            prof = await database["influencer_profiles"].find_one({"user_id": uid_str})
            if prof and str(prof["_id"]) in inf_candidates:
                is_influencer = True

        biz_id = str(primary.get("business_id") or (hr_doc or {}).get("business_id") or "")
        hirer_id = str(primary.get("hirer_id") or (hr_doc or {}).get("hirer_id") or "")
        is_business = bool(hirer_id and uid_str == hirer_id)
        if not is_business and biz_id and ObjectId.is_valid(biz_id):
            biz_raw = await database["businesses"].find_one({"_id": ObjectId(biz_id)})
            if biz_raw and MarketplaceService._extract_business_owner_id(biz_raw) == uid_str:
                is_business = True

        is_admin = (user_role or "").lower() == "admin"
        if not (is_influencer or is_business or is_admin):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not authorized to access this collaboration workspace.",
            )

        if is_admin and not is_influencer and not is_business:
            role_label = "admin"
        elif is_influencer and not is_business:
            role_label = "influencer"
        else:
            role_label = "business"

        return hr_doc, collab_doc, role_label, database

    @staticmethod
    def _effective_status(hr_doc: Optional[Dict[str, Any]], collab_doc: Optional[Dict[str, Any]]) -> str:
        raw = None
        if collab_doc:
            raw = collab_doc.get("canonical_status") or collab_doc.get("status")
        if not raw and hr_doc:
            raw = hr_doc.get("status")
        return normalize_collab_status(raw)

    @staticmethod
    def _require_accepted_editable(current_status: str) -> None:
        if current_status in {"PENDING", "NEGOTIATION"}:
            raise HTTPException(
                status_code=400,
                detail="Collaboration request must be accepted before managing campaign deliverables or submissions.",
            )
        if current_status in TERMINAL_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot modify a {current_status} collaboration.",
            )

    @staticmethod
    async def _actor_name(user_id: str, role_label: str, hr_doc: Optional[Dict[str, Any]], collab_doc: Optional[Dict[str, Any]], database: Any) -> str:
        if role_label == "business":
            return str((collab_doc or {}).get("brand_name") or (hr_doc or {}).get("business_name") or "Business")
        if role_label == "influencer":
            return str((hr_doc or {}).get("influencer_name") or (hr_doc or {}).get("influencer_username") or "Creator")
        u = await database["users"].find_one({"_id": ObjectId(user_id)}) if ObjectId.is_valid(user_id) else None
        return (u.get("name") if u else None) or "Admin"

    @classmethod
    async def _persist_both(
        cls,
        hr_doc: Optional[Dict[str, Any]],
        collab_doc: Optional[Dict[str, Any]],
        set_fields: Dict[str, Any],
        database: Any,
        hr_extra: Optional[Dict[str, Any]] = None,
        collab_extra: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        now = utc_now()
        base_set = {**set_fields, "updated_at": now}
        updated_hr = hr_doc
        updated_collab = collab_doc

        if hr_doc:
            hr_payload = {**base_set, **(hr_extra or {})}
            await database["hiring_requests"].update_one({"_id": hr_doc["_id"]}, {"$set": hr_payload})
            updated_hr = await database["hiring_requests"].find_one({"_id": hr_doc["_id"]})

        if collab_doc:
            c_payload = {**base_set, **(collab_extra or {})}
            if "status" in c_payload:
                canon = normalize_collab_status(c_payload["status"])
                c_payload["canonical_status"] = canon
                c_payload["status"] = _to_collab_collection_status(canon)
            await database["collaborations"].update_one({"_id": collab_doc["_id"]}, {"$set": c_payload})
            updated_collab = await database["collaborations"].find_one({"_id": collab_doc["_id"]})

        return updated_hr, updated_collab

    @classmethod
    async def _append_activity(
        cls,
        hr_doc: Optional[Dict[str, Any]],
        collab_doc: Optional[Dict[str, Any]],
        event_type: str,
        actor_id: str,
        actor_role: str,
        actor_name: str,
        title: str,
        description: str,
        meta: Optional[Dict[str, Any]],
        database: Any,
    ) -> Dict[str, Any]:
        now = utc_now()
        event = {
            "id": str(ObjectId()),
            "event_type": event_type,
            "actor_id": str(actor_id),
            "actor_role": actor_role,
            "actor_name": actor_name,
            "title": sanitize_text(title, 180),
            "description": sanitize_text(description, 500),
            "timestamp": to_iso(now),
            "meta": meta or {},
        }
        if collab_doc:
            await database["collaborations"].update_one(
                {"_id": collab_doc["_id"]},
                {"$push": {"activity_history": event}, "$set": {"updated_at": now}},
            )
        if hr_doc:
            await database["hiring_requests"].update_one(
                {"_id": hr_doc["_id"]},
                {"$push": {"activity_history": event}, "$set": {"updated_at": now}},
            )

        # Also mirror into influencer_activities for creator dashboard feed
        inf_uid = str((hr_doc or {}).get("influencer_user_id") or (collab_doc or {}).get("influencer_id") or "")
        if inf_uid:
            await InfluencerDashboardService.record_activity(
                user_id=inf_uid,
                activity_type=event_type,
                title=title,
                description=description,
                meta={**(meta or {}), "collaboration_id": str((collab_doc or hr_doc)["_id"])},
                dedupe_key=f"ws_act:{event['id']}",
                created_at=now,
                db=database,
            )
        return event

    @classmethod
    async def _ensure_structured_deliverables(
        cls,
        hr_doc: Optional[Dict[str, Any]],
        collab_doc: Optional[Dict[str, Any]],
        database: Any,
    ) -> List[Dict[str, Any]]:
        primary = collab_doc or hr_doc or {}
        existing = primary.get("deliverable_items")
        if not existing and hr_doc and collab_doc:
            existing = hr_doc.get("deliverable_items") or collab_doc.get("deliverable_items")

        if isinstance(existing, list) and len(existing) > 0:
            return existing

        raw_strings = sanitize_string_list(primary.get("deliverables"), max_items=20, max_item_len=180)
        if not raw_strings and hr_doc:
            raw_strings = sanitize_string_list(hr_doc.get("deliverables"), max_items=20, max_item_len=180)
        if not raw_strings:
            return []

        now_iso = to_iso(utc_now())
        platform = (
            (hr_doc or {}).get("social_platform")
            or (((hr_doc or {}).get("platforms") or ["Instagram"])[0] if isinstance((hr_doc or {}).get("platforms"), list) else "Instagram")
        )
        items: List[Dict[str, Any]] = []
        for idx, text in enumerate(raw_strings):
            low = text.lower()
            d_type = "Custom"
            if "reel" in low:
                d_type = "Instagram Reel"
            elif "story" in low or "stories" in low:
                d_type = "Story"
            elif "photo" in low:
                d_type = "Product Photography"
            elif "video" in low:
                d_type = "Promotional Video"
            elif "post" in low:
                d_type = "Instagram Post"

            items.append(
                {
                    "id": f"deliv_{idx + 1}_{str(primary.get('_id'))[-6:]}",
                    "title": text,
                    "type": d_type,
                    "description": "",
                    "platform": platform,
                    "due_date": (collab_doc or hr_doc or {}).get("end_date") or (
                        to_iso(primary["deadline"]) if isinstance(primary.get("deadline"), datetime) else primary.get("deadline")
                    ),
                    "status": "CONTENT_PENDING",
                    "latest_submission_id": None,
                    "submission_count": 0,
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
            )

        await cls._persist_both(
            hr_doc,
            collab_doc,
            {"deliverable_items": items, "deliverables": [i["title"] for i in items]},
            database,
        )
        return items

    @staticmethod
    def _compute_progress(status_str: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
        total = len(items)
        approved = sum(1 for i in items if str(i.get("status") or "").upper() in {"APPROVED", "COMPLETED"})
        under_review = sum(1 for i in items if str(i.get("status") or "").upper() == "UNDER_REVIEW")
        submitted = sum(1 for i in items if str(i.get("status") or "").upper() == "SUBMITTED")
        rev_req = sum(1 for i in items if str(i.get("status") or "").upper() == "REVISION_REQUESTED")
        pending = max(0, total - approved - under_review - submitted - rev_req)

        if status_str == "COMPLETED":
            pct = 100
        elif status_str == "CANCELLED":
            pct = 0
        elif total > 0:
            weighted = (approved * 1.0) + ((submitted + under_review) * 0.6) + (rev_req * 0.4)
            pct = max(10 if status_str != "PENDING" else 0, min(99, int(round((weighted / total) * 100))))
        else:
            pct = {
                "PENDING": 0,
                "NEGOTIATION": 5,
                "ACCEPTED": 15,
                "IN_PROGRESS": 35,
                "CONTENT_PENDING": 35,
                "SUBMITTED": 65,
                "UNDER_REVIEW": 75,
                "REVISION_REQUESTED": 55,
                "APPROVED": 90,
            }.get(status_str, 0)

        return {
            "total_deliverables": total,
            "approved_deliverables": approved,
            "submitted_deliverables": submitted + under_review,
            "revision_requested_deliverables": rev_req,
            "pending_deliverables": pending,
            "percentage": pct,
        }

    @staticmethod
    def _compute_deadline_info(
        start_val: Any,
        deadline_val: Any,
        status_str: str,
        deliverable_items: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        now = utc_now()
        dl_dt = None
        if isinstance(deadline_val, datetime):
            dl_dt = deadline_val if deadline_val.tzinfo else deadline_val.replace(tzinfo=timezone.utc)
        elif isinstance(deadline_val, str) and deadline_val.strip():
            try:
                dl_dt = parse_iso_datetime(deadline_val, "deadline")
            except HTTPException:
                dl_dt = None

        is_terminal = status_str in TERMINAL_STATUSES
        is_overdue = False
        is_upcoming = False
        hours_remaining: Optional[int] = None
        days_remaining: Optional[int] = None

        if dl_dt:
            delta_sec = (dl_dt - now).total_seconds()
            hours_remaining = int(round(delta_sec / 3600))
            days_remaining = int(delta_sec // 86400) if delta_sec >= 0 else -int(abs(delta_sec) // 86400 + 1)
            if not is_terminal:
                if delta_sec < 0:
                    is_overdue = True
                elif delta_sec <= 72 * 3600:
                    is_upcoming = True

        overdue_deliverables: List[Dict[str, Any]] = []
        if not is_terminal:
            for item in deliverable_items:
                if str(item.get("status") or "").upper() in {"APPROVED", "COMPLETED"}:
                    continue
                d_raw = item.get("due_date")
                if not d_raw:
                    continue
                try:
                    d_dt = d_raw if isinstance(d_raw, datetime) else parse_iso_datetime(str(d_raw))
                    if d_dt and d_dt < now:
                        overdue_deliverables.append(
                            {"id": item["id"], "title": item["title"], "due_date": to_iso(d_dt)}
                        )
                except Exception:
                    continue

        return {
            "start_date": to_iso(start_val) if start_val else None,
            "deadline": to_iso(dl_dt) if dl_dt else (str(deadline_val) if deadline_val else None),
            "is_overdue": is_overdue,
            "is_upcoming": is_upcoming,
            "hours_remaining": hours_remaining,
            "days_remaining": days_remaining,
            "overdue_deliverables": overdue_deliverables,
        }

    # ── 2. Collaboration Workspace View & Update ─────────────────────────────

    @classmethod
    async def get_workspace(
        cls,
        collab_or_hr_id: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        hr_doc, collab_doc, viewer_role, database = await cls.resolve_pair(
            collab_or_hr_id, user_id, user_role, db
        )
        primary = collab_doc or hr_doc
        canonical_id = str((collab_doc or hr_doc)["_id"])
        hr_id = str(hr_doc["_id"]) if hr_doc else None

        deliverable_items = await cls._ensure_structured_deliverables(hr_doc, collab_doc, database)

        # Gather submissions belonging to either collab._id or hr._id
        id_candidates = [str(primary["_id"])]
        if hr_id and hr_id not in id_candidates:
            id_candidates.append(hr_id)
        if collab_doc and str(collab_doc["_id"]) not in id_candidates:
            id_candidates.append(str(collab_doc["_id"]))

        sub_docs = await database["content_submissions"].find(
            {"collaboration_id": {"$in": id_candidates}}
        ).sort("submitted_at", -1).to_list(length=200)

        formatted_subs = [cls._format_submission(s) for s in sub_docs]
        current_status = cls._effective_status(hr_doc, collab_doc)

        progress = cls._compute_progress(current_status, deliverable_items)
        start_val = (collab_doc or {}).get("start_date") or (hr_doc or {}).get("start_date") or primary.get("created_at")
        deadline_val = (collab_doc or {}).get("deadline") or (hr_doc or {}).get("deadline") or (hr_doc or {}).get("end_date")
        deadline_info = cls._compute_deadline_info(start_val, deadline_val, current_status, deliverable_items)

        # Upcoming deadline notification check (within 48h, deduplicated)
        if deadline_info["is_upcoming"] and deadline_info["hours_remaining"] is not None and deadline_info["hours_remaining"] <= 48:
            await cls._notify_upcoming_deadline(hr_doc, collab_doc, deadline_info, database)

        # Activity timeline sorted newest-first
        raw_activity = list((collab_doc or {}).get("activity_history") or (hr_doc or {}).get("activity_history") or [])
        if not raw_activity and hr_doc and isinstance(hr_doc.get("audit_trail"), list):
            for idx, au in enumerate(hr_doc["audit_trail"]):
                raw_activity.append(
                    {
                        "id": f"audit_{idx}",
                        "event_type": au.get("action") or "status_updated",
                        "actor_id": str(au.get("by_user_id") or ""),
                        "actor_role": str(au.get("by_role") or ""),
                        "actor_name": str(au.get("by_role") or "participant").title(),
                        "title": f"Status: {au.get('status', current_status)}",
                        "description": au.get("note") or "",
                        "timestamp": au.get("timestamp") or to_iso(primary.get("created_at")),
                        "meta": {"status": au.get("status")},
                    }
                )
        raw_activity.sort(key=lambda x: str(x.get("timestamp") or ""), reverse=True)

        # Business & Influencer public info
        base_formatted = (
            await MarketplaceService.format_collaboration_request(hr_doc, viewer_user_id=user_id, viewer_role=viewer_role, db=database)
            if hr_doc
            else {}
        )

        allowed_actions: List[str] = []
        if current_status in EDITABLE_WORKSPACE_STATUSES:
            if viewer_role == "business":
                allowed_actions = ["add_deliverable", "update_deadline", "review_submission", "approve", "request_revision", "complete", "cancel"]
            elif viewer_role == "influencer":
                allowed_actions = ["submit_content", "update_progress"]

        return {
            "id": canonical_id,
            "collaboration_id": str(collab_doc["_id"]) if collab_doc else canonical_id,
            "hiring_request_id": hr_id,
            "business_id": str(primary.get("business_id") or ""),
            "business_name": base_formatted.get("business_name") or primary.get("brand_name") or "Brand Partner",
            "business": base_formatted.get("business") or {"id": str(primary.get("business_id") or ""), "business_name": primary.get("brand_name") or "Brand Partner"},
            "influencer_id": str(primary.get("influencer_id") or ""),
            "influencer_user_id": str((hr_doc or {}).get("influencer_user_id") or primary.get("influencer_id") or ""),
            "influencer_name": base_formatted.get("influencer_name") or "",
            "influencer_username": base_formatted.get("influencer_username") or "",
            "influencer": base_formatted.get("influencer") or {"user_id": str(primary.get("influencer_id") or "")},
            "campaign_title": primary.get("campaign_title") or primary.get("campaign_name") or primary.get("title") or "Brand Collaboration",
            "campaign_description": primary.get("campaign_description") or primary.get("campaign_objectives") or "",
            "additional_requirements": primary.get("additional_requirements") or (hr_doc or {}).get("special_instructions"),
            "agreed_budget": float(primary.get("agreed_price") or primary.get("agreed_budget") or primary.get("proposed_budget") or 0.0),
            "currency": (hr_doc or {}).get("currency") or "INR",
            "platforms": (hr_doc or {}).get("platforms") or ["Instagram"],
            "deliverables": [i["title"] for i in deliverable_items],
            "deliverable_items": deliverable_items,
            "submissions": formatted_subs,
            "start_date": deadline_info["start_date"],
            "deadline": deadline_info["deadline"],
            "deadline_info": deadline_info,
            "status": current_status,
            "progress": progress,
            "activity_history": raw_activity,
            "allowed_actions": allowed_actions,
            "chat_active": current_status in CHAT_ENABLED_STATUSES,
            "conversation_id": (collab_doc or hr_doc or {}).get("conversation_id"),
            "created_at": to_iso(primary.get("created_at")),
            "updated_at": to_iso(primary.get("updated_at")),
        }

    @classmethod
    async def update_workspace_details(
        cls,
        collab_or_hr_id: str,
        user_id: str,
        user_role: str,
        payload: Dict[str, Any],
        db: Any = None,
    ) -> Dict[str, Any]:
        hr_doc, collab_doc, role_label, database = await cls.resolve_pair(
            collab_or_hr_id, user_id, user_role, db
        )
        if role_label not in {"business", "admin"}:
            raise HTTPException(status_code=403, detail="Only the participating business can update campaign details or deadlines.")

        current_status = cls._effective_status(hr_doc, collab_doc)
        cls._require_accepted_editable(current_status)

        primary = collab_doc or hr_doc
        updates: Dict[str, Any] = {}
        changed: List[str] = []

        if payload.get("campaign_title"):
            title = sanitize_text(payload["campaign_title"], 200)
            if len(title) < 3:
                raise HTTPException(status_code=400, detail="Campaign title must be at least 3 characters.")
            updates["campaign_title"] = title
            updates["campaign_name"] = title
            updates["title"] = title
            changed.append("campaign_title")

        if payload.get("campaign_description") is not None:
            desc = sanitize_text(payload["campaign_description"], 3000)
            updates["campaign_description"] = desc
            updates["campaign_objectives"] = desc
            changed.append("campaign_description")

        if payload.get("additional_requirements") is not None:
            req = sanitize_text(payload["additional_requirements"], 2000)
            updates["additional_requirements"] = req
            updates["special_instructions"] = req
            changed.append("additional_requirements")

        old_start = primary.get("start_date") or (hr_doc or {}).get("start_date")
        old_deadline = primary.get("deadline") or (hr_doc or {}).get("deadline") or (hr_doc or {}).get("end_date")

        new_start_dt = parse_iso_datetime(payload["start_date"], "start_date") if payload.get("start_date") else (
            old_start if isinstance(old_start, datetime) else parse_iso_datetime(str(old_start)) if old_start else None
        )
        new_deadline_dt = parse_iso_datetime(payload["deadline"], "deadline") if payload.get("deadline") else (
            old_deadline if isinstance(old_deadline, datetime) else parse_iso_datetime(str(old_deadline)) if old_deadline else None
        )

        if new_start_dt and new_deadline_dt and new_deadline_dt < new_start_dt:
            raise HTTPException(status_code=400, detail="Campaign deadline cannot be earlier than start date.")

        deadline_changed = False
        if payload.get("start_date") and new_start_dt:
            updates["start_date"] = new_start_dt
            changed.append("start_date")
            deadline_changed = True
        if payload.get("deadline") and new_deadline_dt:
            updates["deadline"] = new_deadline_dt
            updates["end_date"] = to_iso(new_deadline_dt)
            changed.append("deadline")
            deadline_changed = True

        if not updates:
            return await cls.get_workspace(collab_or_hr_id, user_id, user_role, database)

        hr_doc, collab_doc = await cls._persist_both(hr_doc, collab_doc, updates, database)
        actor_name = await cls._actor_name(user_id, role_label, hr_doc, collab_doc, database)

        if deadline_changed:
            reason = sanitize_text(payload.get("reason") or "", 500)
            await cls._append_activity(
                hr_doc,
                collab_doc,
                event_type="deadline_updated",
                actor_id=user_id,
                actor_role=role_label,
                actor_name=actor_name,
                title="Campaign Deadline Updated",
                description=f"Deadline updated to {to_iso(new_deadline_dt) if new_deadline_dt else 'updated'}{f' ({reason})' if reason else ''}.",
                meta={
                    "old_deadline": to_iso(old_deadline) if old_deadline else None,
                    "new_deadline": to_iso(new_deadline_dt) if new_deadline_dt else None,
                    "new_start_date": to_iso(new_start_dt) if new_start_dt else None,
                    "reason": reason,
                },
                database=database,
            )
            await cls._notify_counterparty(
                hr_doc,
                collab_doc,
                recipient_role="influencer",
                notif_type="deadline_updated",
                title="Campaign Deadline Updated",
                message=f"{actor_name} updated campaign deadline to {to_iso(new_deadline_dt) if new_deadline_dt else 'new date'}.",
                dedupe_key=f"ws:deadline:{str((collab_doc or hr_doc)['_id'])}:{to_iso(new_deadline_dt)}",
                database=database,
            )
        else:
            await cls._append_activity(
                hr_doc,
                collab_doc,
                event_type="campaign_updated",
                actor_id=user_id,
                actor_role=role_label,
                actor_name=actor_name,
                title="Campaign Details Updated",
                description=f"Updated campaign fields ({', '.join(changed)}).",
                meta={"changed_fields": changed},
                database=database,
            )

        return await cls.get_workspace(collab_or_hr_id, user_id, user_role, database)

    # ── 3. Deliverables CRUD ─────────────────────────────────────────────────

    @classmethod
    async def list_deliverables(
        cls,
        collab_or_hr_id: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        ws = await cls.get_workspace(collab_or_hr_id, user_id, user_role, db)
        return {
            "collaboration_id": ws["collaboration_id"],
            "deliverables": ws["deliverable_items"],
            "total": len(ws["deliverable_items"]),
            "overdue_deliverables": ws["deadline_info"]["overdue_deliverables"],
        }

    @classmethod
    async def add_deliverable(
        cls,
        collab_or_hr_id: str,
        user_id: str,
        user_role: str,
        payload: Dict[str, Any],
        db: Any = None,
    ) -> Dict[str, Any]:
        hr_doc, collab_doc, role_label, database = await cls.resolve_pair(
            collab_or_hr_id, user_id, user_role, db
        )
        if role_label not in {"business", "admin"}:
            raise HTTPException(status_code=403, detail="Only the business owner can add deliverables.")

        current_status = cls._effective_status(hr_doc, collab_doc)
        cls._require_accepted_editable(current_status)

        items = await cls._ensure_structured_deliverables(hr_doc, collab_doc, database)
        title = sanitize_text(payload.get("title"), 180)
        if len(title) < 2:
            raise HTTPException(status_code=400, detail="Deliverable title is required.")

        due_dt = parse_iso_datetime(payload.get("due_date"), "due_date") if payload.get("due_date") else None
        primary = collab_doc or hr_doc
        start_val = primary.get("start_date") or (hr_doc or {}).get("start_date")
        start_dt = start_val if isinstance(start_val, datetime) else parse_iso_datetime(str(start_val)) if start_val else None
        if due_dt and start_dt and due_dt < start_dt:
            raise HTTPException(status_code=400, detail="Deliverable due_date cannot precede campaign start date.")

        now_iso = to_iso(utc_now())
        new_item = {
            "id": str(ObjectId()),
            "title": title,
            "type": sanitize_text(payload.get("type") or "Custom", 80) or "Custom",
            "description": sanitize_text(payload.get("description") or "", 1500),
            "platform": sanitize_text(payload.get("platform") or "Instagram", 60),
            "due_date": to_iso(due_dt) if due_dt else None,
            "status": "CONTENT_PENDING",
            "latest_submission_id": None,
            "submission_count": 0,
            "created_by": str(user_id),
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        items.append(new_item)

        updates: Dict[str, Any] = {
            "deliverable_items": items,
            "deliverables": [i["title"] for i in items],
        }
        if current_status == "APPROVED":
            updates["status"] = "IN_PROGRESS"

        hr_doc, collab_doc = await cls._persist_both(hr_doc, collab_doc, updates, database)
        actor_name = await cls._actor_name(user_id, role_label, hr_doc, collab_doc, database)
        await cls._append_activity(
            hr_doc,
            collab_doc,
            event_type="deliverable_added",
            actor_id=user_id,
            actor_role=role_label,
            actor_name=actor_name,
            title=f"Deliverable Added: {title}",
            description=f"Added {new_item['type']} deliverable '{title}'.",
            meta={"deliverable_id": new_item["id"], "type": new_item["type"], "due_date": new_item["due_date"]},
            database=database,
        )
        await cls._notify_counterparty(
            hr_doc,
            collab_doc,
            recipient_role="influencer",
            notif_type="new_deliverable_assigned",
            title=f"New Deliverable Assigned: {title}",
            message=f"{actor_name} added '{title}' ({new_item['type']}) to your collaboration.",
            dedupe_key=f"ws:deliv:{new_item['id']}:assigned",
            database=database,
        )
        return new_item

    @classmethod
    async def update_deliverable(
        cls,
        collab_or_hr_id: str,
        deliverable_id: str,
        user_id: str,
        user_role: str,
        payload: Dict[str, Any],
        db: Any = None,
    ) -> Dict[str, Any]:
        hr_doc, collab_doc, role_label, database = await cls.resolve_pair(
            collab_or_hr_id, user_id, user_role, db
        )
        if role_label not in {"business", "admin"}:
            raise HTTPException(status_code=403, detail="Only the business owner can edit deliverables.")

        current_status = cls._effective_status(hr_doc, collab_doc)
        cls._require_accepted_editable(current_status)

        items = await cls._ensure_structured_deliverables(hr_doc, collab_doc, database)
        target = next((i for i in items if str(i.get("id")) == deliverable_id), None)
        if not target:
            raise HTTPException(status_code=404, detail="Deliverable not found")

        if payload.get("title"):
            target["title"] = sanitize_text(payload["title"], 180)
        if payload.get("type"):
            target["type"] = sanitize_text(payload["type"], 80)
        if payload.get("description") is not None:
            target["description"] = sanitize_text(payload["description"], 1500)
        if payload.get("platform"):
            target["platform"] = sanitize_text(payload["platform"], 60)
        if payload.get("due_date") is not None:
            due_dt = parse_iso_datetime(payload["due_date"], "due_date") if payload["due_date"] else None
            target["due_date"] = to_iso(due_dt) if due_dt else None
        target["updated_at"] = to_iso(utc_now())

        hr_doc, collab_doc = await cls._persist_both(
            hr_doc,
            collab_doc,
            {"deliverable_items": items, "deliverables": [i["title"] for i in items]},
            database,
        )
        actor_name = await cls._actor_name(user_id, role_label, hr_doc, collab_doc, database)
        await cls._append_activity(
            hr_doc,
            collab_doc,
            event_type="deliverable_updated",
            actor_id=user_id,
            actor_role=role_label,
            actor_name=actor_name,
            title=f"Deliverable Updated: {target['title']}",
            description=f"Updated deliverable '{target['title']}'.",
            meta={"deliverable_id": deliverable_id},
            database=database,
        )
        return target

    @classmethod
    async def delete_deliverable(
        cls,
        collab_or_hr_id: str,
        deliverable_id: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        hr_doc, collab_doc, role_label, database = await cls.resolve_pair(
            collab_or_hr_id, user_id, user_role, db
        )
        if role_label not in {"business", "admin"}:
            raise HTTPException(status_code=403, detail="Only the business owner can remove deliverables.")

        current_status = cls._effective_status(hr_doc, collab_doc)
        cls._require_accepted_editable(current_status)

        items = await cls._ensure_structured_deliverables(hr_doc, collab_doc, database)
        target = next((i for i in items if str(i.get("id")) == deliverable_id), None)
        if not target:
            raise HTTPException(status_code=404, detail="Deliverable not found")
        if str(target.get("status") or "").upper() in {"APPROVED", "COMPLETED"}:
            raise HTTPException(status_code=400, detail="Cannot delete an already approved deliverable.")

        remaining = [i for i in items if str(i.get("id")) != deliverable_id]
        hr_doc, collab_doc = await cls._persist_both(
            hr_doc,
            collab_doc,
            {"deliverable_items": remaining, "deliverables": [i["title"] for i in remaining]},
            database,
        )
        actor_name = await cls._actor_name(user_id, role_label, hr_doc, collab_doc, database)
        await cls._append_activity(
            hr_doc,
            collab_doc,
            event_type="deliverable_removed",
            actor_id=user_id,
            actor_role=role_label,
            actor_name=actor_name,
            title=f"Deliverable Removed: {target['title']}",
            description=f"Removed deliverable '{target['title']}'.",
            meta={"deliverable_id": deliverable_id},
            database=database,
        )
        return {"deleted": True, "deliverable_id": deliverable_id}

    # ── 4. Content Submissions & File Uploads ────────────────────────────────

    @staticmethod
    def _format_submission(doc: Dict[str, Any]) -> Dict[str, Any]:
        raw_status = str(doc.get("status") or "SUBMITTED").upper()
        if raw_status == "PENDING_REVIEW":
            raw_status = "SUBMITTED"
        elif raw_status == "CHANGES_REQUESTED":
            raw_status = "REVISION_REQUESTED"
        return {
            "id": str(doc["_id"]),
            "collaboration_id": str(doc.get("collaboration_id") or ""),
            "hiring_request_id": doc.get("hiring_request_id"),
            "deliverable_id": doc.get("deliverable_id"),
            "influencer_id": str(doc.get("influencer_id") or ""),
            "business_id": str(doc.get("business_id") or ""),
            "version": int(doc.get("version") or 1),
            "is_revision": bool(doc.get("is_revision", False)),
            "content_type": doc.get("content_type") or "reel",
            "media_url": doc.get("media_url") or "",
            "live_links": doc.get("live_links") or ([doc["live_url"]] if doc.get("live_url") else []),
            "supporting_files": doc.get("supporting_files") or [],
            "caption": doc.get("caption") or "",
            "hashtags": doc.get("hashtags") or "",
            "platform": doc.get("platform") or "Instagram",
            "notes": doc.get("notes") or "",
            "live_url": doc.get("live_url"),
            "status": raw_status,
            "feedback": doc.get("feedback"),
            "reviewed_by": doc.get("reviewed_by"),
            "reviewed_at": to_iso(doc["reviewed_at"]) if doc.get("reviewed_at") else None,
            "approved_at": to_iso(doc["approved_at"]) if doc.get("approved_at") else None,
            "submitted_at": to_iso(doc.get("submitted_at") or doc.get("created_at")),
        }

    @classmethod
    async def upload_supporting_file(
        cls,
        collab_or_hr_id: str,
        user_id: str,
        user_role: str,
        file: UploadFile,
        db: Any = None,
    ) -> Dict[str, Any]:
        hr_doc, collab_doc, _, _ = await cls.resolve_pair(collab_or_hr_id, user_id, user_role, db)
        current_status = cls._effective_status(hr_doc, collab_doc)
        cls._require_accepted_editable(current_status)

        orig_name = Path(getattr(file, "filename", "") or "asset").name
        ext = os.path.splitext(orig_name)[1].lower()
        if ext not in ALLOWED_UPLOAD_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file extension '{ext}'. Allowed: {', '.join(sorted(ALLOWED_UPLOAD_EXTENSIONS))}.",
            )
        mime = (getattr(file, "content_type", "") or "").lower()
        if mime and mime not in ALLOWED_UPLOAD_MIME_TYPES:
            raise HTTPException(status_code=400, detail=f"Unsupported MIME type '{mime}'.")

        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if len(raw_bytes) > MAX_UPLOAD_SIZE_BYTES:
            raise HTTPException(status_code=400, detail="File size exceeds maximum limit of 20MB.")

        folder_key = str((collab_doc or hr_doc)["_id"])
        dest_dir = Path("uploads") / "collaborations" / folder_key
        dest_dir.mkdir(parents=True, exist_ok=True)
        unique_name = f"{uuid.uuid4().hex[:14]}{ext}"
        with open(dest_dir / unique_name, "wb") as f:
            f.write(raw_bytes)

        return {
            "url": f"/uploads/collaborations/{folder_key}/{unique_name}",
            "filename": sanitize_text(orig_name, 200),
            "mime_type": mime or "application/octet-stream",
            "size_bytes": len(raw_bytes),
        }

    @classmethod
    async def submit_content(
        cls,
        collab_or_hr_id: str,
        user_id: str,
        user_role: str,
        payload: Dict[str, Any],
        db: Any = None,
    ) -> Dict[str, Any]:
        hr_doc, collab_doc, role_label, database = await cls.resolve_pair(
            collab_or_hr_id, user_id, user_role, db
        )
        if role_label != "influencer" and (user_role or "").lower() != "admin":
            raise HTTPException(status_code=403, detail="Only the assigned influencer can submit campaign content.")

        current_status = cls._effective_status(hr_doc, collab_doc)
        cls._require_accepted_editable(current_status)

        canonical_collab_id = str((collab_doc or hr_doc)["_id"])
        hr_id = str(hr_doc["_id"]) if hr_doc else None
        items = await cls._ensure_structured_deliverables(hr_doc, collab_doc, database)

        deliv_id = sanitize_text(payload.get("deliverable_id") or "", 100) or None
        target_deliv = None
        if deliv_id:
            target_deliv = next((i for i in items if str(i.get("id")) == deliv_id), None)
            if not target_deliv:
                raise HTTPException(status_code=404, detail="Referenced deliverable not found in this collaboration.")
        elif len(items) == 1:
            target_deliv = items[0]
            deliv_id = target_deliv["id"]

        media_url_raw = (payload.get("media_url") or "").strip()
        live_url_raw = (payload.get("live_url") or "").strip()
        live_links = [
            validate_safe_file_url(u, "live_link")
            for u in (payload.get("live_links") or [])
            if isinstance(u, str) and u.strip()
        ]
        if live_url_raw:
            live_url_clean = validate_safe_file_url(live_url_raw, "live_url")
            if live_url_clean not in live_links:
                live_links.insert(0, live_url_clean)
        else:
            live_url_clean = live_links[0] if live_links else None

        media_url = validate_safe_file_url(media_url_raw, "media_url") if media_url_raw else (live_links[0] if live_links else "")

        clean_files: List[Dict[str, Any]] = []
        for sf in payload.get("supporting_files") or []:
            if isinstance(sf, dict) and sf.get("url"):
                clean_files.append(
                    {
                        "url": validate_safe_file_url(sf["url"], "supporting_file.url"),
                        "filename": sanitize_text(sf.get("filename") or "attachment", 200),
                        "mime_type": sanitize_text(sf.get("mime_type") or "", 120),
                        "size_bytes": int(sf["size_bytes"]) if sf.get("size_bytes") is not None else None,
                    }
                )

        if not media_url and not clean_files and not live_links:
            raise HTTPException(
                status_code=400,
                detail="Submission requires a media_url, supporting_files, or live_links.",
            )

        # Immutable versioning across collaboration (+ deliverable)
        id_candidates = list({i for i in [canonical_collab_id, hr_id] if i})
        ver_query: Dict[str, Any] = {"collaboration_id": {"$in": id_candidates}}
        if deliv_id:
            ver_query["deliverable_id"] = deliv_id
        prior_count = await database["content_submissions"].count_documents(ver_query)
        version = int(prior_count) + 1
        is_revision = version > 1 or current_status == "REVISION_REQUESTED" or (
            target_deliv is not None and str(target_deliv.get("status") or "").upper() == "REVISION_REQUESTED"
        )

        now = utc_now()
        sub_doc: Dict[str, Any] = {
            "collaboration_id": canonical_collab_id,
            "hiring_request_id": hr_id,
            "deliverable_id": deliv_id,
            "influencer_id": str((hr_doc or {}).get("influencer_user_id") or (collab_doc or {}).get("influencer_id") or user_id),
            "business_id": str((collab_doc or hr_doc)["business_id"]),
            "version": version,
            "is_revision": is_revision,
            "content_type": sanitize_text(payload.get("content_type") or "reel", 60),
            "media_url": media_url,
            "live_links": live_links,
            "supporting_files": clean_files,
            "caption": sanitize_text(payload.get("caption") or "", 2200),
            "hashtags": sanitize_text(payload.get("hashtags") or "", 500),
            "platform": sanitize_text(payload.get("platform") or "Instagram", 60),
            "notes": sanitize_text(payload.get("notes") or "", 2000),
            "live_url": live_url_clean,
            "status": "SUBMITTED",
            "feedback": None,
            "reviewed_by": None,
            "reviewed_at": None,
            "approved_at": None,
            "submitted_at": now,
            "created_at": now,
            "updated_at": now,
        }
        res = await database["content_submissions"].insert_one(sub_doc)
        sub_doc["_id"] = res.inserted_id
        sub_id = str(res.inserted_id)

        if target_deliv is not None:
            target_deliv["status"] = "SUBMITTED"
            target_deliv["latest_submission_id"] = sub_id
            target_deliv["submission_count"] = int(target_deliv.get("submission_count") or 0) + 1
            target_deliv["updated_at"] = to_iso(now)

        hr_doc, collab_doc = await cls._persist_both(
            hr_doc,
            collab_doc,
            {"status": "SUBMITTED", "deliverable_items": items},
            database,
        )

        actor_name = await cls._actor_name(user_id, role_label, hr_doc, collab_doc, database)
        ev_type = "revision_submitted" if is_revision else "content_submitted"
        ev_title = (
            f"Revision Submitted (v{version})"
            if is_revision
            else f"Content Submitted (v{version})"
        )
        deliv_label = f" for '{target_deliv['title']}'" if target_deliv else ""
        await cls._append_activity(
            hr_doc,
            collab_doc,
            event_type=ev_type,
            actor_id=user_id,
            actor_role=role_label,
            actor_name=actor_name,
            title=f"{ev_title}{deliv_label}",
            description=sub_doc["notes"] or f"{actor_name} submitted content{deliv_label}.",
            meta={"submission_id": sub_id, "deliverable_id": deliv_id, "version": version},
            database=database,
        )
        await cls._notify_counterparty(
            hr_doc,
            collab_doc,
            recipient_role="business",
            notif_type=ev_type,
            title=f"{ev_title}{deliv_label}",
            message=f"{actor_name} submitted content{deliv_label} for review.",
            dedupe_key=f"ws:sub:{sub_id}",
            database=database,
        )
        return cls._format_submission(sub_doc)

    @classmethod
    async def list_submissions(
        cls,
        collab_or_hr_id: str,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> List[Dict[str, Any]]:
        hr_doc, collab_doc, _, database = await cls.resolve_pair(
            collab_or_hr_id, user_id, user_role, db
        )
        id_candidates = list({
            str(d["_id"]) for d in (hr_doc, collab_doc) if d is not None
        })
        docs = await database["content_submissions"].find(
            {"collaboration_id": {"$in": id_candidates}}
        ).sort("submitted_at", -1).to_list(length=200)
        return [cls._format_submission(s) for s in docs]

    # ── 5. Review, Revision Request & Approval Workflow ──────────────────────

    @classmethod
    async def review_submission(
        cls,
        collab_or_hr_id: str,
        submission_id: Optional[str],
        user_id: str,
        user_role: str,
        payload: Dict[str, Any],
        db: Any = None,
    ) -> Dict[str, Any]:
        hr_doc, collab_doc, role_label, database = await cls.resolve_pair(
            collab_or_hr_id, user_id, user_role, db
        )
        if role_label not in {"business", "admin"}:
            raise HTTPException(status_code=403, detail="Only the business owner can review submissions.")

        current_status = cls._effective_status(hr_doc, collab_doc)
        cls._require_accepted_editable(current_status)

        id_candidates = list({
            str(d["_id"]) for d in (hr_doc, collab_doc) if d is not None
        })

        # Resolve target submission (explicit submission_id OR latest submission for deliverable/collab)
        sub_doc = None
        if submission_id:
            sub_oid = validate_object_id(submission_id, "submission_id")
            sub_doc = await database["content_submissions"].find_one(
                {"_id": sub_oid, "collaboration_id": {"$in": id_candidates}}
            )
            if not sub_doc:
                raise HTTPException(status_code=404, detail="Submission not found in this collaboration.")
        else:
            q: Dict[str, Any] = {"collaboration_id": {"$in": id_candidates}}
            if payload.get("deliverable_id"):
                q["deliverable_id"] = payload["deliverable_id"]
            sub_doc = await database["content_submissions"].find_one(q, sort=[("submitted_at", -1)])
            if not sub_doc:
                raise HTTPException(status_code=404, detail="No submissions found to review.")

        action = str(payload.get("action") or "").strip().lower()
        action_map = {
            "under_review": "UNDER_REVIEW",
            "in_review": "UNDER_REVIEW",
            "review": "UNDER_REVIEW",
            "approve": "APPROVED",
            "approved": "APPROVED",
            "request_revision": "REVISION_REQUESTED",
            "revision_requested": "REVISION_REQUESTED",
            "changes_requested": "REVISION_REQUESTED",
            "revision": "REVISION_REQUESTED",
            "reject": "REVISION_REQUESTED",
        }
        if action not in action_map:
            raise HTTPException(
                status_code=400,
                detail="Invalid review action. Must be under_review, approve, or request_revision.",
            )
        next_sub_status = action_map[action]
        prev_sub_status = str(sub_doc.get("status") or "").upper()
        if prev_sub_status == "APPROVED":
            raise HTTPException(status_code=400, detail="This submission has already been approved.")

        feedback = sanitize_text(payload.get("feedback") or "", 2000)
        if next_sub_status == "REVISION_REQUESTED" and not feedback:
            raise HTTPException(
                status_code=400,
                detail="Feedback notes are required when requesting revisions.",
            )

        now = utc_now()
        sub_updates: Dict[str, Any] = {
            "status": next_sub_status,
            "feedback": feedback or sub_doc.get("feedback"),
            "reviewed_by": str(user_id),
            "reviewed_at": now,
            "updated_at": now,
        }
        if next_sub_status == "APPROVED":
            sub_updates["approved_at"] = now

        await database["content_submissions"].update_one({"_id": sub_doc["_id"]}, {"$set": sub_updates})
        updated_sub = await database["content_submissions"].find_one({"_id": sub_doc["_id"]})

        items = await cls._ensure_structured_deliverables(hr_doc, collab_doc, database)
        target_deliv_id = str(sub_doc.get("deliverable_id") or payload.get("deliverable_id") or "")
        target_deliv = next((i for i in items if str(i.get("id")) == target_deliv_id), None)
        if target_deliv is not None:
            target_deliv["status"] = next_sub_status
            target_deliv["latest_submission_id"] = str(sub_doc["_id"])
            target_deliv["updated_at"] = to_iso(now)

        # Compute aggregate campaign status
        if next_sub_status == "REVISION_REQUESTED":
            next_campaign_status = "REVISION_REQUESTED"
        elif next_sub_status == "UNDER_REVIEW":
            next_campaign_status = "UNDER_REVIEW"
        elif next_sub_status == "APPROVED":
            if not items or all(str(i.get("status") or "").upper() in {"APPROVED", "COMPLETED"} for i in items):
                next_campaign_status = "APPROVED"
            else:
                next_campaign_status = "IN_PROGRESS"
        else:
            next_campaign_status = current_status

        hr_doc, collab_doc = await cls._persist_both(
            hr_doc,
            collab_doc,
            {"status": next_campaign_status, "deliverable_items": items},
            database,
            hr_extra={"review_notes": feedback} if feedback else None,
        )

        actor_name = await cls._actor_name(user_id, role_label, hr_doc, collab_doc, database)
        sub_id_str = str(sub_doc["_id"])
        deliv_label = f" for '{target_deliv['title']}'" if target_deliv else ""

        if next_sub_status == "APPROVED":
            ev_type = "deliverable_approved"
            ev_title = f"Deliverable Approved{deliv_label}"
            notif_title = ev_title
            notif_msg = f"{actor_name} approved submission v{sub_doc.get('version', 1)}{deliv_label}."
        elif next_sub_status == "REVISION_REQUESTED":
            ev_type = "revision_requested"
            ev_title = f"Revision Requested{deliv_label}"
            notif_title = ev_title
            notif_msg = f"{actor_name} requested revisions{deliv_label}: {feedback}"
        else:
            ev_type = "review_started"
            ev_title = f"Submission Under Review{deliv_label}"
            notif_title = ev_title
            notif_msg = f"{actor_name} is reviewing submission v{sub_doc.get('version', 1)}{deliv_label}."

        await cls._append_activity(
            hr_doc,
            collab_doc,
            event_type=ev_type,
            actor_id=user_id,
            actor_role=role_label,
            actor_name=actor_name,
            title=ev_title,
            description=feedback or notif_msg,
            meta={"submission_id": sub_id_str, "deliverable_id": target_deliv_id or None, "status": next_sub_status},
            database=database,
        )
        if feedback and next_sub_status != "REVISION_REQUESTED":
            await cls._append_activity(
                hr_doc,
                collab_doc,
                event_type="feedback_received",
                actor_id=user_id,
                actor_role=role_label,
                actor_name=actor_name,
                title=f"Feedback Added{deliv_label}",
                description=feedback,
                meta={"submission_id": sub_id_str},
                database=database,
            )

        await cls._notify_counterparty(
            hr_doc,
            collab_doc,
            recipient_role="influencer",
            notif_type=ev_type,
            title=notif_title,
            message=notif_msg,
            dedupe_key=f"ws:rev:{sub_id_str}:{next_sub_status}",
            database=database,
        )

        ws = await cls.get_workspace(collab_or_hr_id, user_id, user_role, database)
        return {
            "submission": cls._format_submission(updated_sub),
            "workspace": ws,
        }

    # ── 6. Campaign Progress Lifecycle ───────────────────────────────────────

    @classmethod
    async def update_progress(
        cls,
        collab_or_hr_id: str,
        user_id: str,
        user_role: str,
        target_status: str,
        note: Optional[str] = None,
        db: Any = None,
    ) -> Dict[str, Any]:
        hr_doc, collab_doc, role_label, database = await cls.resolve_pair(
            collab_or_hr_id, user_id, user_role, db
        )
        current_status = cls._effective_status(hr_doc, collab_doc)
        next_status = normalize_collab_status(target_status)

        if target_status.upper() not in ALLOWED_TRANSITIONS:
            raise HTTPException(status_code=400, detail=f"Invalid campaign status '{target_status}'.")
        if current_status in TERMINAL_STATUSES:
            raise HTTPException(status_code=400, detail=f"Cannot change status of a {current_status} campaign.")
        if next_status not in ALLOWED_TRANSITIONS.get(current_status, set()):
            raise HTTPException(status_code=400, detail=f"Invalid campaign transition from {current_status} to {next_status}.")

        if role_label == "influencer" and next_status not in {"IN_PROGRESS", "CONTENT_PENDING"}:
            raise HTTPException(
                status_code=403,
                detail=f"Influencer cannot set campaign status directly to {next_status}.",
            )

        items = await cls._ensure_structured_deliverables(hr_doc, collab_doc, database)
        now = utc_now()
        updates: Dict[str, Any] = {"status": next_status}
        if next_status == "IN_PROGRESS":
            updates["started_at"] = (hr_doc or collab_doc or {}).get("started_at") or now
        elif next_status == "COMPLETED":
            updates["completed_at"] = now
            for it in items:
                if str(it.get("status") or "").upper() == "APPROVED":
                    it["status"] = "COMPLETED"
                    it["updated_at"] = to_iso(now)
            updates["deliverable_items"] = items
        elif next_status == "CANCELLED":
            updates["cancelled_at"] = now

        hr_doc, collab_doc = await cls._persist_both(hr_doc, collab_doc, updates, database)
        actor_name = await cls._actor_name(user_id, role_label, hr_doc, collab_doc, database)
        clean_note = sanitize_text(note or "", 1000)

        ev_type = {
            "IN_PROGRESS": "campaign_started",
            "COMPLETED": "campaign_completed",
            "CANCELLED": "campaign_cancelled",
        }.get(next_status, "progress_updated")
        ev_title = f"Campaign {next_status.replace('_', ' ').title()}"
        await cls._append_activity(
            hr_doc,
            collab_doc,
            event_type=ev_type,
            actor_id=user_id,
            actor_role=role_label,
            actor_name=actor_name,
            title=ev_title,
            description=clean_note or f"{actor_name} updated campaign status to {next_status.replace('_', ' ')}.",
            meta={"from_status": current_status, "status": next_status},
            database=database,
        )

        if next_status in {"COMPLETED", "CANCELLED"}:
            cid = str((collab_doc or hr_doc)["_id"])
            for target_role in ("influencer", "business"):
                await cls._notify_counterparty(
                    hr_doc,
                    collab_doc,
                    recipient_role=target_role,
                    notif_type=ev_type,
                    title=ev_title,
                    message=clean_note or f"Campaign status changed to {next_status.replace('_', ' ')}.",
                    dedupe_key=f"ws:progress:{cid}:{next_status}:{target_role}",
                    database=database,
                )

        return await cls.get_workspace(collab_or_hr_id, user_id, user_role, database)

    # ── 7. Deadlines & Activity Endpoints ────────────────────────────────────

    @classmethod
    async def list_upcoming_deadlines(
        cls,
        user_id: str,
        user_role: str,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        uid_str = str(user_id)
        norm_role = (user_role or "").lower()

        if norm_role in {"businessman", "business", "merchant", "brand"}:
            biz = await MarketplaceService._find_business_for_owner(uid_str, database)
            or_q: List[Dict[str, Any]] = [{"hirer_id": uid_str}]
            if biz:
                or_q.append({"business_id": str(biz["_id"])})
            query = {"$or": or_q}
        else:
            prof = await database["influencer_profiles"].find_one({"user_id": uid_str})
            or_q = [{"influencer_user_id": uid_str}, {"influencer_id": uid_str}]
            if prof:
                or_q.append({"influencer_id": str(prof["_id"])})
            query = {"$or": or_q}

        hrs = await database["hiring_requests"].find(query).to_list(length=200)
        collabs = await database["collaborations"].find(query).to_list(length=200)

        seen_pairs: Set[str] = set()
        results: List[Dict[str, Any]] = []
        hr_by_id = {str(h["_id"]): h for h in hrs}

        for c in collabs:
            cid = str(c["_id"])
            hr = hr_by_id.get(str(c.get("hiring_request_id") or ""))
            if hr:
                seen_pairs.add(str(hr["_id"]))
            st = cls._effective_status(hr, c)
            if st in {"PENDING", "NEGOTIATION", "DECLINED", "COMPLETED", "CANCELLED"}:
                continue
            dl_info = cls._compute_deadline_info(
                c.get("start_date") or (hr or {}).get("start_date"),
                c.get("deadline") or (hr or {}).get("deadline") or (hr or {}).get("end_date"),
                st,
                c.get("deliverable_items") or [],
            )
            if dl_info["deadline"] or dl_info["overdue_deliverables"]:
                if dl_info["is_upcoming"] and dl_info["hours_remaining"] is not None and dl_info["hours_remaining"] <= 48:
                    await cls._notify_upcoming_deadline(hr, c, dl_info, database)
                results.append(
                    {
                        "collaboration_id": cid,
                        "hiring_request_id": str(hr["_id"]) if hr else None,
                        "campaign_title": c.get("campaign_title") or c.get("campaign_name") or c.get("title") or "Collaboration",
                        "status": st,
                        **dl_info,
                    }
                )

        for hr in hrs:
            hid = str(hr["_id"])
            if hid in seen_pairs:
                continue
            st = cls._effective_status(hr, None)
            if st in {"PENDING", "NEGOTIATION", "DECLINED", "COMPLETED", "CANCELLED"}:
                continue
            dl_info = cls._compute_deadline_info(
                hr.get("start_date"),
                hr.get("deadline") or hr.get("end_date"),
                st,
                hr.get("deliverable_items") or [],
            )
            if dl_info["deadline"] or dl_info["overdue_deliverables"]:
                if dl_info["is_upcoming"] and dl_info["hours_remaining"] is not None and dl_info["hours_remaining"] <= 48:
                    await cls._notify_upcoming_deadline(hr, None, dl_info, database)
                results.append(
                    {
                        "collaboration_id": str(hr.get("collaboration_id") or hid),
                        "hiring_request_id": hid,
                        "campaign_title": hr.get("campaign_title") or hr.get("campaign_name") or "Collaboration",
                        "status": st,
                        **dl_info,
                    }
                )

        results.sort(key=lambda r: (0 if r["is_overdue"] else 1, r["deadline"] or "9999"))
        return {"items": results, "total": len(results)}

    @classmethod
    async def list_activity_history(
        cls,
        collab_or_hr_id: str,
        user_id: str,
        user_role: str,
        page: int = 1,
        limit: int = 20,
        db: Any = None,
    ) -> Dict[str, Any]:
        ws = await cls.get_workspace(collab_or_hr_id, user_id, user_role, db)
        page = max(1, int(page))
        limit = max(1, min(100, int(limit)))
        all_events = ws["activity_history"]
        total = len(all_events)
        start = (page - 1) * limit
        return {
            "items": all_events[start : start + limit],
            "total": total,
            "page": page,
            "limit": limit,
            "has_more": (start + limit) < total,
        }

    # ── Notification Helpers ─────────────────────────────────────────────────

    @staticmethod
    async def _notify_counterparty(
        hr_doc: Optional[Dict[str, Any]],
        collab_doc: Optional[Dict[str, Any]],
        recipient_role: str,
        notif_type: str,
        title: str,
        message: str,
        dedupe_key: str,
        database: Any,
    ) -> None:
        primary = collab_doc or hr_doc or {}
        cid = str(primary.get("_id") or "")
        hr_id = str((hr_doc or {}).get("_id") or primary.get("hiring_request_id") or cid)
        if recipient_role == "influencer":
            uid = str((hr_doc or {}).get("influencer_user_id") or primary.get("influencer_id") or "")
            action_url = f"/influencer/collaborations/{hr_id}"
        else:
            uid = str((hr_doc or {}).get("hirer_id") or primary.get("hirer_id") or "")
            if not uid and primary.get("business_id") and ObjectId.is_valid(str(primary["business_id"])):
                biz = await database["businesses"].find_one({"_id": ObjectId(str(primary["business_id"]))})
                if biz:
                    uid = MarketplaceService._extract_business_owner_id(biz)
            action_url = f"/business/collaborations/{hr_id}"

        if uid:
            await InfluencerDashboardService.create_notification_idempotent(
                user_id=uid,
                notif_type=notif_type,
                title=title,
                message=message,
                dedupe_key=dedupe_key,
                action_url=action_url,
                meta={"collaboration_id": cid, "hiring_request_id": hr_id},
                db=database,
            )

    @classmethod
    async def _notify_upcoming_deadline(
        cls,
        hr_doc: Optional[Dict[str, Any]],
        collab_doc: Optional[Dict[str, Any]],
        dl_info: Dict[str, Any],
        database: Any,
    ) -> None:
        primary = collab_doc or hr_doc or {}
        cid = str(primary.get("_id") or "")
        camp_title = primary.get("campaign_title") or primary.get("campaign_name") or primary.get("title") or "Campaign"
        dl_str = str(dl_info.get("deadline") or "")[:10]
        hrs_rem = dl_info.get("hours_remaining")
        for role in ("influencer", "business"):
            await cls._notify_counterparty(
                hr_doc,
                collab_doc,
                recipient_role=role,
                notif_type="deadline_upcoming",
                title=f"Upcoming Deadline: {camp_title}",
                message=f"'{camp_title}' deadline is in ~{hrs_rem}h ({dl_str}).",
                dedupe_key=f"ws:dl_soon:{cid}:{dl_str}:{role}",
                database=database,
            )

