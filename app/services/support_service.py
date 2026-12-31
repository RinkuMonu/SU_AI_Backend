"""Unified Support Center service serving Business, Influencer, and Admin accounts."""

from __future__ import annotations

import logging
import math
import os
import random
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from bson import ObjectId
from fastapi import HTTPException, UploadFile, status

from app.ai.openai_client import get_openai_client
from app.core.config import settings
from app.core.database import get_database
from app.core.security import normalize_role_helper
from app.services.chat_ws_manager import chat_ws_manager
from app.services.influencer_dashboard_service import (
    InfluencerDashboardService,
    sanitize_text,
    to_iso,
    utc_now,
    validate_object_id,
)

logger = logging.getLogger(__name__)

ALLOWED_SUPPORT_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".pdf"}
ALLOWED_SUPPORT_MIME_TYPES = {
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/gif",
    "application/pdf",
}
MAX_SUPPORT_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB


class SupportService:
    """Multi-role support ticket & live conversation service backed by MongoDB."""

    @staticmethod
    def _canonical_role(raw_role: Optional[str]) -> str:
        norm = normalize_role_helper(raw_role)
        if norm == "businessman":
            return "business"
        if norm in {"influencer", "admin"}:
            return norm
        return "user"

    @staticmethod
    async def _resolve_user_identity(user_id: str, role_label: str, database: Any) -> Tuple[str, Optional[str]]:
        u = await database["users"].find_one({"_id": ObjectId(user_id)}) if ObjectId.is_valid(user_id) else None
        name = (u.get("fullName") or u.get("name") or "") if u else ""
        avatar = (u.get("profileImageUrl") or u.get("image")) if u else None
        if role_label == "influencer":
            prof = await database["influencer_profiles"].find_one({"user_id": user_id})
            if prof:
                name = prof.get("full_name") or prof.get("fullName") or name or prof.get("username") or "Creator"
                avatar = prof.get("profile_image") or prof.get("profileImageUrl") or avatar
        elif role_label == "business":
            biz = await database["businesses"].find_one(
                {"$or": [{"owner_id": user_id}, {"ownerId": user_id}, {"user_id": user_id}]}
            )
            if biz:
                name = biz.get("business_name") or biz.get("name") or name or "Business User"
                avatar = biz.get("logo_url") or biz.get("logo") or avatar
        return (name.strip() or "DhandaGrow User", avatar)

    @staticmethod
    def _validate_attachments(attachments: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        clean: List[Dict[str, Any]] = []
        for att in attachments or []:
            if not isinstance(att, dict) or not att.get("url"):
                continue
            url = sanitize_text(str(att["url"]), 1200)
            if ".." in url or "\\" in url or not url.startswith(("http://", "https://", "/uploads/")):
                raise HTTPException(status_code=400, detail="Invalid attachment URL format.")
            clean.append(
                {
                    "url": url,
                    "filename": sanitize_text(att.get("filename") or "attachment", 200),
                    "mime_type": sanitize_text(att.get("mime_type") or "", 120) or None,
                    "size_bytes": int(att["size_bytes"]) if att.get("size_bytes") is not None else None,
                }
            )
        return clean

    @staticmethod
    def _format_message(doc: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": str(doc["_id"]),
            "conversation_id": str(doc["conversation_id"]),
            "sender_id": str(doc["sender_id"]),
            "sender": doc.get("sender_type") or ("agent" if doc.get("sender_role") == "admin" else "user"),
            "sender_role": doc.get("sender_role") or "user",
            "sender_name": doc.get("sender_name") or "User",
            "text": doc.get("text") or "",
            "attachments": doc.get("attachments") or [],
            "read": bool(doc.get("read", False)),
            "timestamp": to_iso(doc.get("created_at")),
            "created_at": to_iso(doc.get("created_at")),
        }

    @classmethod
    def _format_conversation(cls, doc: Dict[str, Any], messages: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        conv_id = str(doc["_id"])
        return {
            "id": conv_id,
            "ticket_number": doc.get("ticket_number") or f"SUP-{conv_id[-4:].upper()}",
            "user_id": str(doc.get("user_id") or ""),
            "user_role": doc.get("user_role") or "user",
            "user_name": doc.get("user_name") or "User",
            "user_avatar": doc.get("user_avatar"),
            "subject": doc.get("subject") or "",
            "related_feature": doc.get("related_feature") or "General Support",
            "status": doc.get("status") or "Active",
            "rating": doc.get("rating"),
            "unread_count": int(doc.get("unread_count") or 0),
            "last_message": doc.get("last_message") or "",
            "last_updated": to_iso(doc.get("updated_at") or doc.get("created_at")),
            "created_at": to_iso(doc.get("created_at")),
            "updated_at": to_iso(doc.get("updated_at") or doc.get("created_at")),
            "messages": messages if messages is not None else [],
        }

    @staticmethod
    def _fallback_support_reply(user_name: str, role_label: str, related_feature: str, latest_text: str) -> str:
        low = (latest_text or "").strip().lower()
        feat_low = (related_feature or "").strip().lower()
        first_name = (user_name or "there").split()[0]

        if low in {"hi", "hii", "hello", "hey", "hlo", "namaste"} or len(low) <= 4:
            return (
                f"Hi {first_name}! Welcome to DhandaGrow Support. "
                f"I'm your Support Assistant for {related_feature or 'General Support'}. "
                "Please share the details of your question (such as a collaboration ID, payout issue, or profile detail) and I'll help right away."
            )
        if any(k in low or k in feat_low for k in ("payout", "payment", "earning", "billing", "invoice", "refund")):
            return (
                f"Hi {first_name}, thanks for reaching out regarding {related_feature or 'Payments & Billing'}. "
                "Approved collaboration payouts typically settle within 3 business days to your verified bank/UPI details, and GST invoices are available under Billing. "
                "If a specific transaction is delayed, please share the Collaboration or Order ID so our specialist team can check it immediately."
            )
        if any(k in low or k in feat_low for k in ("collab", "campaign", "deliverable", "brand", "request", "hiring")):
            return (
                f"Hi {first_name}, I can help with your {related_feature or 'Collaboration'} query. "
                "You can track incoming and sent collaboration requests, negotiate terms, and submit/review deliverables directly in your Collaborations Workspace. "
                "Let me know the campaign name or issue you're seeing and I'll assist."
            )
        if any(k in low or k in feat_low for k in ("verify", "verification", "profile", "social", "instagram", "youtube")):
            return (
                f"Hi {first_name}, regarding {related_feature or 'Account & Verification'}: "
                "connecting a social handle enables analytics sync, while platform verification is reviewed separately from your profile checklist. "
                "Share what you'd like to update or verify and our team will guide you."
            )
        return (
            f"Thanks for contacting DhandaGrow Support, {first_name}! "
            f"We've logged your message under '{related_feature or 'General Support'}'. "
            "Could you share a few more details or a screenshot if applicable? A support specialist can also follow up directly in this thread."
        )

    @classmethod
    async def _generate_ai_support_reply(
        cls,
        user_name: str,
        role_label: str,
        subject: str,
        related_feature: str,
        history_msgs: List[Dict[str, Any]],
        latest_text: str,
    ) -> str:
        # Do not interrupt if a human admin specialist has already replied
        if any(m.get("sender_role") == "admin" for m in history_msgs):
            return ""

        client = get_openai_client()
        if client:
            try:
                system_prompt = (
                    "You are DhandaGrow AI Support Assistant helping Business and Influencer users in the Support & Help Center. "
                    "Be concise (2-4 sentences), polite, accurate, and actionable. "
                    "Platform capabilities: Business-Influencer Discovery, Two-Way Collaboration Requests (Incoming/Sent), "
                    "Deliverables & Revision Workspace, Payouts/Earnings/Billing, Profile & Social Verification, and AI Content Studio. "
                    "Never invent account balances, transaction IDs, or fake guarantees; if account-specific investigation is needed, "
                    "ask for the relevant reference/collaboration ID and note a human specialist can review it in this ticket."
                )
                chat_messages: List[Dict[str, str]] = [
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "system",
                        "content": f"User: {user_name} (role: {role_label}) | Ticket Subject: {subject} | Category: {related_feature}",
                    },
                ]
                for m in history_msgs[-8:]:
                    txt = (m.get("text") or "").strip()
                    if not txt:
                        continue
                    role = "assistant" if m.get("sender_type") == "agent" else "user"
                    chat_messages.append({"role": role, "content": txt[:1000]})
                if latest_text and (not history_msgs or history_msgs[-1].get("text") != latest_text):
                    chat_messages.append({"role": "user", "content": latest_text[:1000]})

                resp = await client.chat.completions.create(
                    model=getattr(settings, "OPENAI_TEXT_MODEL", "gpt-4.1-mini"),
                    messages=chat_messages,
                    temperature=0.4,
                    max_tokens=220,
                )
                ai_text = (resp.choices[0].message.content or "").strip()
                if ai_text:
                    return ai_text[:2000]
            except Exception as exc:
                logger.warning("Support AI reply fallback triggered: %s", exc)

        return cls._fallback_support_reply(user_name, role_label, related_feature, latest_text)

    @classmethod
    async def _insert_assistant_reply(
        cls,
        conv_doc: Dict[str, Any],
        history_msgs: List[Dict[str, Any]],
        latest_text: str,
        database: Any,
    ) -> Optional[Dict[str, Any]]:
        conv_id = str(conv_doc["_id"])
        user_id = str(conv_doc.get("user_id") or "")
        role_label = str(conv_doc.get("user_role") or "user")
        user_name = str(conv_doc.get("user_name") or "User")
        subject = str(conv_doc.get("subject") or "Support Request")
        related_feature = str(conv_doc.get("related_feature") or "General Support")

        reply_text = await cls._generate_ai_support_reply(
            user_name=user_name,
            role_label=role_label,
            subject=subject,
            related_feature=related_feature,
            history_msgs=history_msgs,
            latest_text=latest_text,
        )
        if not reply_text:
            return None

        reply_now = utc_now()
        bot_msg = {
            "conversation_id": conv_id,
            "sender_id": "support-assistant",
            "sender_role": "support_assistant",
            "sender_type": "agent",
            "sender_name": "DhandaGrow Support Assistant",
            "text": reply_text,
            "attachments": [],
            "read": False,
            "created_at": reply_now,
        }
        b_res = await database["support_messages"].insert_one(bot_msg)
        bot_msg["_id"] = b_res.inserted_id

        await database["support_conversations"].update_one(
            {"_id": conv_doc["_id"]},
            {
                "$set": {
                    "last_message": reply_text[:200],
                    "last_message_at": reply_now,
                    "updated_at": reply_now,
                }
            },
        )
        conv_doc["last_message"] = reply_text[:200]
        conv_doc["last_message_at"] = reply_now
        conv_doc["updated_at"] = reply_now

        formatted_bot = cls._format_message(bot_msg)
        try:
            await chat_ws_manager.send_to_user(
                user_id,
                {"event": "support_message_received", "conversation_id": conv_id, "message": formatted_bot},
            )
        except Exception:
            pass
        return formatted_bot

    @classmethod
    async def create_conversation(
        cls,
        user_id: str,
        raw_role: Optional[str],
        payload: Dict[str, Any],
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        now = utc_now()
        role_label = cls._canonical_role(raw_role)
        if role_label not in {"business", "influencer", "admin"}:
            raise HTTPException(status_code=403, detail="Role selection required before contacting support.")

        subject = sanitize_text(payload.get("subject"), 220)
        message_text = sanitize_text(payload.get("message"), 4000)
        related_feature = sanitize_text(payload.get("related_feature") or "General Support", 120)
        if len(subject) < 3:
            raise HTTPException(status_code=400, detail="Subject must be at least 3 characters.")
        if not message_text:
            raise HTTPException(status_code=400, detail="Initial support message is required.")

        clean_attachments = cls._validate_attachments(payload.get("attachments"))
        user_name, user_avatar = await cls._resolve_user_identity(user_id, role_label, database)

        conv_doc = {
            "ticket_number": f"SUP-{random.randint(10000, 99999)}",
            "user_id": str(user_id),
            "user_role": role_label,
            "user_name": user_name,
            "user_avatar": user_avatar,
            "subject": subject,
            "related_feature": related_feature,
            "status": "Active",
            "rating": None,
            "unread_count": 0,
            "admin_unread_count": 1,
            "last_message": message_text[:200],
            "last_message_at": now,
            "created_at": now,
            "updated_at": now,
        }
        res = await database["support_conversations"].insert_one(conv_doc)
        conv_doc["_id"] = res.inserted_id
        conv_id = str(res.inserted_id)

        msg_doc = {
            "conversation_id": conv_id,
            "sender_id": str(user_id),
            "sender_role": role_label,
            "sender_type": "user",
            "sender_name": user_name,
            "text": message_text,
            "attachments": clean_attachments,
            "read": False,
            "created_at": now,
        }
        m_res = await database["support_messages"].insert_one(msg_doc)
        msg_doc["_id"] = m_res.inserted_id

        # Notify admins if any exist + push WS confirmation to creator/business user
        try:
            await chat_ws_manager.send_to_user(
                str(user_id),
                {
                    "event": "support_conversation_created",
                    "conversation_id": conv_id,
                    "status": "Active",
                },
            )
        except Exception:
            pass

        messages_out = [cls._format_message(msg_doc)]
        bot_reply = await cls._insert_assistant_reply(
            conv_doc=conv_doc,
            history_msgs=[msg_doc],
            latest_text=message_text,
            database=database,
        )
        if bot_reply:
            messages_out.append(bot_reply)

        return cls._format_conversation(conv_doc, messages=messages_out)

    @classmethod
    async def list_conversations(
        cls,
        user_id: str,
        raw_role: Optional[str],
        status_filter: Optional[str] = None,
        role_filter: Optional[str] = None,
        search: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        role_label = cls._canonical_role(raw_role)
        page = max(1, int(page))
        limit = max(1, min(50, int(limit)))

        query: Dict[str, Any] = {}
        if role_label != "admin":
            query["user_id"] = str(user_id)
        elif role_filter and role_filter.lower() in {"business", "influencer"}:
            query["user_role"] = role_filter.lower()

        st_low = (status_filter or "").strip().lower()
        if st_low in {"active", "unresolved"}:
            query["status"] = "Active"
        elif st_low == "resolved":
            query["status"] = "Resolved"
        elif st_low == "closed":
            query["status"] = "Closed"

        docs = await database["support_conversations"].find(query).sort("updated_at", -1).to_list(length=300)
        search_q = (search or "").strip().lower()

        filtered: List[Dict[str, Any]] = []
        for doc in docs:
            if search_q:
                hay = " ".join(
                    [
                        str(doc.get("subject") or ""),
                        str(doc.get("related_feature") or ""),
                        str(doc.get("ticket_number") or ""),
                        str(doc.get("last_message") or ""),
                        str(doc.get("user_name") or ""),
                    ]
                ).lower()
                if search_q not in hay:
                    continue
            cid = str(doc["_id"])
            msgs = await database["support_messages"].find({"conversation_id": cid}).sort("created_at", 1).to_list(length=50)
            filtered.append(cls._format_conversation(doc, messages=[cls._format_message(m) for m in msgs]))

        total = len(filtered)
        total_pages = max(1, math.ceil(total / limit))
        start = (page - 1) * limit
        return {
            "items": filtered[start : start + limit],
            "total": total,
            "page": page,
            "limit": limit,
            "total_pages": total_pages,
            "has_more": (start + limit) < total,
        }

    @classmethod
    async def _authorize(cls, conversation_id: str, user_id: str, raw_role: Optional[str], database: Any) -> Tuple[Dict[str, Any], str]:
        oid = validate_object_id(conversation_id, "conversation_id")
        doc = await database["support_conversations"].find_one({"_id": oid})
        if not doc:
            raise HTTPException(status_code=404, detail="Support conversation not found")
        role_label = cls._canonical_role(raw_role)
        if role_label != "admin" and str(doc.get("user_id")) != str(user_id):
            raise HTTPException(status_code=403, detail="Not authorized to access this support conversation.")
        return doc, role_label

    @classmethod
    async def get_conversation(
        cls,
        conversation_id: str,
        user_id: str,
        raw_role: Optional[str],
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        doc, role_label = await cls._authorize(conversation_id, user_id, raw_role, database)
        cid = str(doc["_id"])
        msgs = await database["support_messages"].find({"conversation_id": cid}).sort("created_at", 1).to_list(length=200)

        # Reset unread_count when owner opens conversation
        if role_label != "admin" and doc.get("unread_count", 0) > 0:
            await database["support_conversations"].update_one({"_id": doc["_id"]}, {"$set": {"unread_count": 0}})
            doc["unread_count"] = 0

        return cls._format_conversation(doc, messages=[cls._format_message(m) for m in msgs])

    @classmethod
    async def send_message(
        cls,
        conversation_id: str,
        user_id: str,
        raw_role: Optional[str],
        payload: Dict[str, Any],
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        doc, role_label = await cls._authorize(conversation_id, user_id, raw_role, database)
        text = sanitize_text(payload.get("text") or "", 4000)
        clean_atts = cls._validate_attachments(payload.get("attachments"))
        if not text and not clean_atts:
            raise HTTPException(status_code=400, detail="Message text or attachment is required.")

        now = utc_now()
        cid = str(doc["_id"])
        if role_label == "admin":
            sender_name = "DhandaGrow Support Specialist"
            sender_type = "agent"
        else:
            sender_name = doc.get("user_name") or "User"
            sender_type = "user"

        msg_doc = {
            "conversation_id": cid,
            "sender_id": str(user_id),
            "sender_role": role_label,
            "sender_type": sender_type,
            "sender_name": sender_name,
            "text": text,
            "attachments": clean_atts,
            "read": False,
            "created_at": now,
        }
        res = await database["support_messages"].insert_one(msg_doc)
        msg_doc["_id"] = res.inserted_id
        msg_id = str(res.inserted_id)

        conv_updates: Dict[str, Any] = {
            "last_message": text or "[Attachment]",
            "last_message_at": now,
            "updated_at": now,
        }
        if role_label != "admin" and doc.get("status") in {"Resolved", "Closed"}:
            conv_updates["status"] = "Active"

        inc_ops = {"unread_count": 1} if role_label == "admin" else {"admin_unread_count": 1}
        await database["support_conversations"].update_one(
            {"_id": doc["_id"]},
            {"$set": conv_updates, "$inc": inc_ops},
        )

        formatted_msg = cls._format_message(msg_doc)

        # Notify recipient on support reply (agent -> user or vice versa) + emit real-time WS
        if role_label == "admin":
            owner_uid = str(doc.get("user_id") or "")
            await InfluencerDashboardService.create_notification_idempotent(
                user_id=owner_uid,
                notif_type="support_message_received",
                title=f"Support Reply: {doc.get('subject') or 'Support Ticket'}",
                message=text[:250] or "New reply from DhandaGrow Support.",
                dedupe_key=f"sup:msg:{msg_id}:{owner_uid}",
                action_url=f"/support?id={cid}" if doc.get("user_role") == "business" else f"/influencer/support?id={cid}",
                meta={"conversation_id": cid, "message_id": msg_id},
                db=database,
            )
            try:
                await chat_ws_manager.send_to_user(
                    owner_uid,
                    {"event": "support_message_received", "conversation_id": cid, "message": formatted_msg},
                )
            except Exception:
                pass
        else:
            try:
                await chat_ws_manager.send_to_user(
                    str(user_id),
                    {"event": "support_message_sent", "conversation_id": cid, "message": formatted_msg},
                )
            except Exception:
                pass
            history_msgs = await database["support_messages"].find({"conversation_id": cid}).sort("created_at", 1).to_list(length=50)
            await cls._insert_assistant_reply(
                conv_doc=doc,
                history_msgs=history_msgs,
                latest_text=text,
                database=database,
            )

        return formatted_msg

    @classmethod
    async def upload_attachment(
        cls,
        conversation_id: str,
        user_id: str,
        raw_role: Optional[str],
        file: UploadFile,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        await cls._authorize(conversation_id, user_id, raw_role, database)

        orig_name = Path(getattr(file, "filename", "") or "support_attachment").name
        ext = os.path.splitext(orig_name)[1].lower()
        if ext not in ALLOWED_SUPPORT_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type '{ext}'. Allowed: PNG, JPG, WEBP, GIF, PDF.",
            )
        mime = (getattr(file, "content_type", "") or "").lower()
        if mime and mime not in ALLOWED_SUPPORT_MIME_TYPES:
            raise HTTPException(status_code=400, detail=f"Unsupported MIME type '{mime}'.")

        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if len(raw_bytes) > MAX_SUPPORT_UPLOAD_BYTES:
            raise HTTPException(status_code=400, detail="File size exceeds 10MB limit.")

        dest_dir = Path("uploads") / "support" / conversation_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{uuid.uuid4().hex[:12]}{ext}"
        with open(dest_dir / fname, "wb") as f:
            f.write(raw_bytes)

        return {
            "url": f"/uploads/support/{conversation_id}/{fname}",
            "filename": sanitize_text(orig_name, 200),
            "mime_type": mime or "application/octet-stream",
            "size_bytes": len(raw_bytes),
        }

    @classmethod
    async def resolve_conversation(
        cls,
        conversation_id: str,
        user_id: str,
        raw_role: Optional[str],
        rating: Optional[int] = None,
        feedback: Optional[str] = None,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        doc, role_label = await cls._authorize(conversation_id, user_id, raw_role, database)
        now = utc_now()
        cid = str(doc["_id"])

        updates: Dict[str, Any] = {"status": "Resolved", "updated_at": now}
        if rating is not None:
            updates["rating"] = int(rating)
        if feedback:
            updates["resolution_feedback"] = sanitize_text(feedback, 1000)

        await database["support_conversations"].update_one({"_id": doc["_id"]}, {"$set": updates})
        await database["support_messages"].insert_one(
            {
                "conversation_id": cid,
                "sender_id": str(user_id),
                "sender_role": role_label,
                "sender_type": "agent",
                "sender_name": "System",
                "text": "This query was marked as Resolved.",
                "attachments": [],
                "read": True,
                "created_at": now,
            }
        )
        return await cls.get_conversation(cid, user_id, raw_role, database)

    @classmethod
    async def reopen_conversation(
        cls,
        conversation_id: str,
        user_id: str,
        raw_role: Optional[str],
        reason: Optional[str] = None,
        db: Any = None,
    ) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        doc, role_label = await cls._authorize(conversation_id, user_id, raw_role, database)
        now = utc_now()
        cid = str(doc["_id"])
        clean_reason = sanitize_text(reason or "", 1000)

        await database["support_conversations"].update_one(
            {"_id": doc["_id"]},
            {"$set": {"status": "Active", "updated_at": now}},
        )
        await database["support_messages"].insert_one(
            {
                "conversation_id": cid,
                "sender_id": str(user_id),
                "sender_role": role_label,
                "sender_type": "user",
                "sender_name": doc.get("user_name") or "User",
                "text": clean_reason or "Conversation reopened.",
                "attachments": [],
                "read": False,
                "created_at": now,
            }
        )
        return await cls.get_conversation(cid, user_id, raw_role, database)

