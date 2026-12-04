"""Async MongoDB service for Support System tickets, messages, notes, and refunds."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4

from bson import ObjectId
from fastapi import HTTPException, status

from app.core.database import get_database
from tools.support.schemas.support_schemas import (
    AddInternalNoteRequest,
    AdminRefundActionRequest,
    AdminReplyRequest,
    AdminUpdateTicketRequest,
    CreateTicketRequest,
    RateTicketRequest,
    SendMessageRequest,
    SupportStatsResponse,
    TicketResponse,
    UpdateUserTicketStatusRequest,
)

COLLECTION_NAME = "support_tickets"

SLA_HOURS_BY_PRIORITY: Dict[str, int] = {
    "Critical": 2,
    "High": 6,
    "Medium": 24,
    "Low": 48,
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _utc_now().isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


def _generate_ticket_number() -> str:
    return f"TKT-{1000 + secrets.randbelow(9000)}"


def _build_ticket_query(ticket_id: str) -> Dict[str, Any]:
    """Match either a readable ticketNumber (TKT-XXXX) or a MongoDB ObjectId."""
    if ObjectId.is_valid(ticket_id):
        return {"$or": [{"_id": ObjectId(ticket_id)}, {"ticketNumber": ticket_id}]}
    return {"ticketNumber": ticket_id}


def _compute_sla_breached(doc: Dict[str, Any]) -> bool:
    if doc.get("status") in ("Resolved", "Closed"):
        return False
    deadline_raw = doc.get("slaDeadline")
    if not deadline_raw:
        return False
    try:
        deadline = datetime.fromisoformat(str(deadline_raw).replace("Z", "+00:00"))
        return _utc_now() > deadline
    except ValueError:
        return False


def _serialize_ticket(doc: Dict[str, Any], include_internal_notes: bool = False) -> TicketResponse:
    """Convert a MongoDB document into a clean TicketResponse."""
    return TicketResponse(
        id=str(doc["_id"]),
        ticketNumber=doc.get("ticketNumber", str(doc["_id"])),
        userId=str(doc.get("userId", "")),
        customerName=doc.get("customerName", "Unknown User"),
        customerEmail=doc.get("customerEmail", ""),
        customerPhone=doc.get("customerPhone"),
        customerAvatar=doc.get("customerAvatar"),
        businessName=doc.get("businessName"),
        businessTier=doc.get("businessTier", "Starter"),
        category=doc.get("category", "General Complaint"),
        relatedFeature=doc.get("relatedFeature"),
        priority=doc.get("priority", "Medium"),
        status=doc.get("status", "Open"),
        subject=doc.get("subject", ""),
        description=doc.get("description", ""),
        assignedTo=doc.get("assignedTo"),
        refund=doc.get("refund"),
        messages=doc.get("messages", []),
        internalNotes=doc.get("internalNotes", []) if include_internal_notes else [],
        resolutionHistory=doc.get("resolutionHistory", []),
        rating=doc.get("rating"),
        slaDeadline=doc.get("slaDeadline", ""),
        isSlaBreached=_compute_sla_breached(doc),
        createdAt=doc.get("createdAt", ""),
        lastActivity=doc.get("lastActivity", ""),
    )


def _get_user_display_name(current_user: Dict[str, Any]) -> str:
    return (
        current_user.get("full_name")
        or current_user.get("name")
        or current_user.get("email")
        or "User"
    )


def _get_user_id(current_user: Dict[str, Any]) -> str:
    return str(current_user.get("_id") or current_user.get("id") or "")


def _infer_category(
    explicit_category: str,
    related_feature: Optional[str],
    subject: str,
    description: str,
    has_refund: bool,
) -> str:
    """Map relatedFeature (and refund/text hints) to an Admin Support category."""
    if has_refund:
        return "Refund Request"
    if explicit_category and explicit_category != "General Complaint":
        return explicit_category

    feature = (related_feature or "").lower()
    text = f"{feature} {subject} {description}".lower()

    if "refund" in text:
        return "Refund Request"
    if any(k in feature for k in ("billing", "plan", "payment", "credit")) or (
        not feature and any(k in text for k in ("billing", "payment", "transaction", "invoice", "razorpay", "cashfree"))
    ):
        return "Payment & Billing"
    if any(k in feature for k in ("website", "domain", "storefront", "hosting")):
        return "Storefront & Domain"
    if any(k in feature for k in ("ai", "reel", "post", "try-on", "photoshoot", "festival", "uni ai", "avatar")):
        return "AI Generation Issue"
    if any(k in text for k in ("payment", "billing", "transaction", "invoice")):
        return "Payment & Billing"
    if any(k in text for k in ("website", "domain", "storefront")):
        return "Storefront & Domain"
    return "General Complaint"


class SupportService:
    """Encapsulates all Support System database operations."""

    @staticmethod
    def _collection():
        db = get_database()
        return db[COLLECTION_NAME]

    @classmethod
    async def _find_ticket_or_404(cls, ticket_id: str) -> Dict[str, Any]:
        doc = await cls._collection().find_one(_build_ticket_query(ticket_id))
        if not doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Support ticket '{ticket_id}' not found.",
            )
        return doc

    @classmethod
    def _ensure_owner_or_admin(cls, doc: Dict[str, Any], current_user: Dict[str, Any]) -> None:
        user_id = _get_user_id(current_user)
        is_admin = current_user.get("role") == "admin" or current_user.get("is_superuser") is True
        if not is_admin and str(doc.get("userId")) != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to access this support ticket.",
            )

    @classmethod
    async def _mark_messages_status(
        cls,
        docs: List[Dict[str, Any]],
        target_sender: str,
        to_status: str,
    ) -> List[Dict[str, Any]]:
        """Update message status ('delivered' or 'read') for a given sender across ticket docs."""
        now_iso = _iso_now()
        allowed_from = {"sent", None} if to_status == "delivered" else {"sent", "delivered", None}

        for doc in docs:
            messages = doc.get("messages") or []
            changed = False
            for msg in messages:
                if msg.get("sender") == target_sender and msg.get("status") in allowed_from:
                    msg["status"] = to_status
                    if not msg.get("deliveredAt"):
                        msg["deliveredAt"] = now_iso
                    if to_status == "read" and not msg.get("readAt"):
                        msg["readAt"] = now_iso
                    changed = True
            if changed:
                await cls._collection().update_one(
                    {"_id": doc["_id"]},
                    {"$set": {"messages": messages}},
                )
        return docs

    @classmethod
    async def create_ticket(
        cls, payload: CreateTicketRequest, current_user: Dict[str, Any]
    ) -> TicketResponse:
        now = _utc_now()
        now_iso = now.isoformat()
        sla_hours = SLA_HOURS_BY_PRIORITY.get(payload.priority, 24)
        sla_deadline = (now + timedelta(hours=sla_hours)).isoformat()

        user_id = _get_user_id(current_user)
        customer_name = _get_user_display_name(current_user)
        customer_email = current_user.get("email", "")
        customer_phone = payload.customerPhone or current_user.get("phone_number")
        customer_avatar = current_user.get("avatar_url") or current_user.get("picture")
        ticket_number = _generate_ticket_number()
        resolved_category = _infer_category(
            explicit_category=payload.category,
            related_feature=payload.relatedFeature,
            subject=payload.subject,
            description=payload.description,
            has_refund=payload.refund is not None,
        )

        initial_message = {
            "id": _new_id("msg"),
            "sender": "user",
            "senderName": customer_name,
            "text": payload.description,
            "timestamp": now_iso,
            "status": "sent",
        }

        auto_ack_message = {
            "id": _new_id("msg"),
            "sender": "agent",
            "senderName": "DhandaGrow Support",
            "text": (
                "Thank you for reaching out! We are assigning a human support agent "
                "to your query right now. Our team will review your request and reply shortly."
            ),
            "timestamp": now_iso,
            "status": "delivered",
            "deliveredAt": now_iso,
        }

        initial_event = {
            "id": _new_id("hist"),
            "action": "Ticket Created",
            "actor": customer_name,
            "timestamp": now_iso,
            "details": f"Ticket {ticket_number} submitted under {resolved_category}.",
            "type": "creation",
        }

        doc: Dict[str, Any] = {
            "ticketNumber": ticket_number,
            "userId": user_id,
            "customerName": customer_name,
            "customerEmail": customer_email,
            "customerPhone": customer_phone,
            "customerAvatar": customer_avatar,
            "businessName": payload.businessName or current_user.get("business_name"),
            "businessTier": payload.businessTier,
            "category": resolved_category,
            "relatedFeature": payload.relatedFeature or resolved_category,
            "priority": payload.priority,
            "status": "Open",
            "subject": payload.subject,
            "description": payload.description,
            "assignedTo": None,
            "refund": payload.refund.model_dump() if payload.refund else None,
            "messages": [initial_message, auto_ack_message],
            "internalNotes": [],
            "resolutionHistory": [initial_event],
            "rating": None,
            "slaDeadline": sla_deadline,
            "createdAt": now_iso,
            "lastActivity": now_iso,
        }

        result = await cls._collection().insert_one(doc)
        doc["_id"] = result.inserted_id
        return _serialize_ticket(doc, include_internal_notes=False)

    @classmethod
    async def list_user_tickets(
        cls,
        current_user: Dict[str, Any],
        status_filter: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[TicketResponse]:
        query: Dict[str, Any] = {"userId": _get_user_id(current_user)}
        if status_filter and status_filter.lower() != "all":
            query["status"] = status_filter
        if search:
            regex = {"$regex": search, "$options": "i"}
            query["$or"] = [
                {"subject": regex},
                {"ticketNumber": regex},
                {"description": regex},
            ]

        cursor = cls._collection().find(query).sort("lastActivity", -1)
        docs = await cursor.to_list(length=200)
        await cls._mark_messages_status(docs, target_sender="agent", to_status="delivered")
        return [_serialize_ticket(doc, include_internal_notes=False) for doc in docs]

    @classmethod
    async def get_user_ticket(
        cls, ticket_id: str, current_user: Dict[str, Any]
    ) -> TicketResponse:
        doc = await cls._find_ticket_or_404(ticket_id)
        cls._ensure_owner_or_admin(doc, current_user)
        await cls._mark_messages_status([doc], target_sender="agent", to_status="delivered")
        return _serialize_ticket(doc, include_internal_notes=False)

    @classmethod
    async def mark_messages_read(
        cls, ticket_id: str, current_user: Dict[str, Any]
    ) -> TicketResponse:
        doc = await cls._find_ticket_or_404(ticket_id)
        cls._ensure_owner_or_admin(doc, current_user)
        await cls._mark_messages_status([doc], target_sender="agent", to_status="read")
        return _serialize_ticket(doc, include_internal_notes=False)

    @classmethod
    async def add_user_message(
        cls, ticket_id: str, payload: SendMessageRequest, current_user: Dict[str, Any]
    ) -> TicketResponse:
        doc = await cls._find_ticket_or_404(ticket_id)
        cls._ensure_owner_or_admin(doc, current_user)

        now_iso = _iso_now()
        sender_name = _get_user_display_name(current_user)
        message = {
            "id": _new_id("msg"),
            "sender": "user",
            "senderName": sender_name,
            "text": payload.text,
            "timestamp": now_iso,
            "status": "sent",
            "imageUrl": payload.imageUrl,
            "imageName": payload.imageName,
        }
        event = {
            "id": _new_id("hist"),
            "action": "Customer Replied",
            "actor": sender_name,
            "timestamp": now_iso,
            "details": payload.text[:160],
            "type": "reply",
        }

        update_fields: Dict[str, Any] = {"lastActivity": now_iso}
        if doc.get("status") in ("Pending Merchant", "Resolved", "Closed"):
            update_fields["status"] = "Open"

        await cls._collection().update_one(
            {"_id": doc["_id"]},
            {
                "$push": {"messages": message, "resolutionHistory": event},
                "$set": update_fields,
            },
        )
        updated = await cls._find_ticket_or_404(str(doc["_id"]))
        return _serialize_ticket(updated, include_internal_notes=False)

    @classmethod
    async def update_user_ticket_status(
        cls,
        ticket_id: str,
        payload: UpdateUserTicketStatusRequest,
        current_user: Dict[str, Any],
    ) -> TicketResponse:
        doc = await cls._find_ticket_or_404(ticket_id)
        cls._ensure_owner_or_admin(doc, current_user)

        now_iso = _iso_now()
        actor = _get_user_display_name(current_user)
        event = {
            "id": _new_id("hist"),
            "action": f"Status Changed to {payload.status}",
            "actor": actor,
            "timestamp": now_iso,
            "details": f"Ticket marked as {payload.status} by user.",
            "type": "status_change",
        }

        await cls._collection().update_one(
            {"_id": doc["_id"]},
            {
                "$set": {"status": payload.status, "lastActivity": now_iso},
                "$push": {"resolutionHistory": event},
            },
        )
        updated = await cls._find_ticket_or_404(str(doc["_id"]))
        return _serialize_ticket(updated, include_internal_notes=False)

    @classmethod
    async def rate_ticket(
        cls, ticket_id: str, payload: RateTicketRequest, current_user: Dict[str, Any]
    ) -> TicketResponse:
        doc = await cls._find_ticket_or_404(ticket_id)
        cls._ensure_owner_or_admin(doc, current_user)

        now_iso = _iso_now()
        await cls._collection().update_one(
            {"_id": doc["_id"]},
            {"$set": {"rating": payload.rating, "lastActivity": now_iso}},
        )
        updated = await cls._find_ticket_or_404(str(doc["_id"]))
        return _serialize_ticket(updated, include_internal_notes=False)

    # --- Admin operations ---

    @classmethod
    async def list_admin_tickets(
        cls,
        status_filter: Optional[str] = None,
        priority_filter: Optional[str] = None,
        category_filter: Optional[str] = None,
        search: Optional[str] = None,
        sla_breached: Optional[bool] = None,
        limit: int = 200,
    ) -> List[TicketResponse]:
        query: Dict[str, Any] = {}
        if status_filter and status_filter.lower() != "all":
            query["status"] = status_filter
        if priority_filter and priority_filter.lower() != "all":
            query["priority"] = priority_filter
        if category_filter and category_filter.lower() != "all":
            query["category"] = category_filter
        if search:
            regex = {"$regex": search, "$options": "i"}
            query["$or"] = [
                {"ticketNumber": regex},
                {"subject": regex},
                {"customerName": regex},
                {"customerEmail": regex},
                {"businessName": regex},
            ]

        cursor = cls._collection().find(query).sort("lastActivity", -1)
        docs = await cursor.to_list(length=limit)
        await cls._mark_messages_status(docs, target_sender="user", to_status="delivered")
        tickets = [_serialize_ticket(doc, include_internal_notes=True) for doc in docs]

        if sla_breached is not None:
            tickets = [t for t in tickets if t.isSlaBreached == sla_breached]
        return tickets

    @classmethod
    async def get_admin_stats(cls) -> SupportStatsResponse:
        docs = await cls._collection().find({}).to_list(length=1000)
        counts = {
            "Open": 0,
            "In Progress": 0,
            "Pending Merchant": 0,
            "Resolved": 0,
            "Closed": 0,
        }
        sla_breached = 0
        refund_pending = 0
        ratings: List[int] = []

        for doc in docs:
            st = doc.get("status", "Open")
            if st in counts:
                counts[st] += 1
            if _compute_sla_breached(doc):
                sla_breached += 1
            refund = doc.get("refund")
            if isinstance(refund, dict) and refund.get("status") == "Pending Approval":
                refund_pending += 1
            if isinstance(doc.get("rating"), int):
                ratings.append(doc["rating"])

        avg_rating = round(sum(ratings) / len(ratings), 2) if ratings else None
        return SupportStatsResponse(
            total=len(docs),
            open=counts["Open"],
            inProgress=counts["In Progress"],
            pendingMerchant=counts["Pending Merchant"],
            resolved=counts["Resolved"],
            closed=counts["Closed"],
            slaBreached=sla_breached,
            refundPending=refund_pending,
            averageRating=avg_rating,
        )

    @classmethod
    async def get_admin_ticket(cls, ticket_id: str) -> TicketResponse:
        doc = await cls._find_ticket_or_404(ticket_id)
        await cls._mark_messages_status([doc], target_sender="user", to_status="delivered")
        return _serialize_ticket(doc, include_internal_notes=True)

    @classmethod
    async def admin_mark_messages_read(cls, ticket_id: str) -> TicketResponse:
        doc = await cls._find_ticket_or_404(ticket_id)
        await cls._mark_messages_status([doc], target_sender="user", to_status="read")
        return _serialize_ticket(doc, include_internal_notes=True)

    @classmethod
    async def admin_update_ticket(
        cls,
        ticket_id: str,
        payload: AdminUpdateTicketRequest,
        admin_user: Dict[str, Any],
    ) -> TicketResponse:
        doc = await cls._find_ticket_or_404(ticket_id)
        now_iso = _iso_now()
        actor = _get_user_display_name(admin_user)

        set_fields: Dict[str, Any] = {"lastActivity": now_iso}
        events: List[Dict[str, Any]] = []

        if payload.status and payload.status != doc.get("status"):
            set_fields["status"] = payload.status
            events.append(
                {
                    "id": _new_id("hist"),
                    "action": f"Status Changed to {payload.status}",
                    "actor": actor,
                    "timestamp": now_iso,
                    "details": f"Status updated from {doc.get('status')} to {payload.status}.",
                    "type": "status_change",
                }
            )

        if payload.priority and payload.priority != doc.get("priority"):
            set_fields["priority"] = payload.priority
            events.append(
                {
                    "id": _new_id("hist"),
                    "action": f"Priority Changed to {payload.priority}",
                    "actor": actor,
                    "timestamp": now_iso,
                    "details": f"Priority updated from {doc.get('priority')} to {payload.priority}.",
                    "type": "status_change",
                }
            )

        if payload.category:
            set_fields["category"] = payload.category

        if payload.assignedTo is not None:
            assignee_dict = payload.assignedTo.model_dump()
            set_fields["assignedTo"] = assignee_dict
            events.append(
                {
                    "id": _new_id("hist"),
                    "action": f"Assigned to {assignee_dict['name']}",
                    "actor": actor,
                    "timestamp": now_iso,
                    "details": f"Ticket assigned to {assignee_dict['name']} ({assignee_dict['role']}).",
                    "type": "assignment",
                }
            )

        update_op: Dict[str, Any] = {"$set": set_fields}
        if events:
            update_op["$push"] = {"resolutionHistory": {"$each": events}}

        await cls._collection().update_one({"_id": doc["_id"]}, update_op)
        updated = await cls._find_ticket_or_404(str(doc["_id"]))
        return _serialize_ticket(updated, include_internal_notes=True)

    @classmethod
    async def admin_reply_ticket(
        cls, ticket_id: str, payload: AdminReplyRequest, admin_user: Dict[str, Any]
    ) -> TicketResponse:
        doc = await cls._find_ticket_or_404(ticket_id)
        now_iso = _iso_now()
        actor = _get_user_display_name(admin_user)

        message = {
            "id": _new_id("msg"),
            "sender": "agent",
            "senderName": actor,
            "text": payload.text,
            "timestamp": now_iso,
            "status": "sent",
            "imageUrl": payload.imageUrl,
            "imageName": payload.imageName,
        }
        event = {
            "id": _new_id("hist"),
            "action": "Support Agent Replied",
            "actor": actor,
            "timestamp": now_iso,
            "details": payload.text[:160],
            "type": "reply",
        }

        next_status = payload.status or (
            "In Progress" if doc.get("status") == "Open" else doc.get("status", "In Progress")
        )

        await cls._collection().update_one(
            {"_id": doc["_id"]},
            {
                "$set": {"status": next_status, "lastActivity": now_iso},
                "$push": {"messages": message, "resolutionHistory": event},
            },
        )
        updated = await cls._find_ticket_or_404(str(doc["_id"]))
        return _serialize_ticket(updated, include_internal_notes=True)

    @classmethod
    async def admin_add_internal_note(
        cls, ticket_id: str, payload: AddInternalNoteRequest, admin_user: Dict[str, Any]
    ) -> TicketResponse:
        doc = await cls._find_ticket_or_404(ticket_id)
        now_iso = _iso_now()
        actor = _get_user_display_name(admin_user)

        note = {
            "id": _new_id("note"),
            "author": actor,
            "authorRole": admin_user.get("role", "Admin"),
            "text": payload.text,
            "timestamp": now_iso,
        }
        event = {
            "id": _new_id("hist"),
            "action": "Internal Note Added",
            "actor": actor,
            "timestamp": now_iso,
            "details": payload.text[:160],
            "type": "note",
        }

        await cls._collection().update_one(
            {"_id": doc["_id"]},
            {
                "$set": {"lastActivity": now_iso},
                "$push": {"internalNotes": note, "resolutionHistory": event},
            },
        )
        updated = await cls._find_ticket_or_404(str(doc["_id"]))
        return _serialize_ticket(updated, include_internal_notes=True)

    @classmethod
    async def admin_update_refund(
        cls, ticket_id: str, payload: AdminRefundActionRequest, admin_user: Dict[str, Any]
    ) -> TicketResponse:
        doc = await cls._find_ticket_or_404(ticket_id)
        refund = doc.get("refund")
        if not isinstance(refund, dict):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This ticket does not have an attached refund request.",
            )

        now_iso = _iso_now()
        actor = _get_user_display_name(admin_user)
        refund["status"] = payload.status
        refund["approvedBy"] = actor

        event = {
            "id": _new_id("hist"),
            "action": f"Refund {payload.status}",
            "actor": actor,
            "timestamp": now_iso,
            "details": payload.note or f"Refund status updated to {payload.status}.",
            "type": "refund",
        }

        set_fields: Dict[str, Any] = {"refund": refund, "lastActivity": now_iso}
        if payload.status == "Processed":
            set_fields["status"] = "Resolved"

        await cls._collection().update_one(
            {"_id": doc["_id"]},
            {
                "$set": set_fields,
                "$push": {"resolutionHistory": event},
            },
        )
        updated = await cls._find_ticket_or_404(str(doc["_id"]))
        return _serialize_ticket(updated, include_internal_notes=True)

    @classmethod
    async def admin_delete_ticket(cls, ticket_id: str) -> Dict[str, Any]:
        doc = await cls._find_ticket_or_404(ticket_id)
        await cls._collection().delete_one({"_id": doc["_id"]})
        return {"deleted": True, "id": str(doc["_id"]), "ticketNumber": doc.get("ticketNumber")}
