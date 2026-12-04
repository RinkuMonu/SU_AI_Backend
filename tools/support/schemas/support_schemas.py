"""Pydantic schemas for Support System user and admin endpoints."""

from __future__ import annotations

from typing import List, Literal, Optional
from pydantic import BaseModel, Field

TicketPriority = Literal["Critical", "High", "Medium", "Low"]
TicketStatus = Literal["Open", "In Progress", "Pending Merchant", "Resolved", "Closed"]
TicketCategory = Literal[
    "Payment & Billing",
    "AI Generation Issue",
    "Refund Request",
    "Storefront & Domain",
    "General Complaint",
    "Technical Support",
]
RefundStatus = Literal["Pending Approval", "Approved", "Rejected", "Processed"]
MessageStatus = Literal["sent", "delivered", "read"]


class TicketAssignee(BaseModel):
    name: str
    role: str = "Support Specialist"
    avatar: Optional[str] = None


class RefundDetails(BaseModel):
    amount: float = Field(..., gt=0)
    currency: str = "INR"
    transactionId: str
    gateway: str = "Cashfree"
    originalDate: Optional[str] = None
    status: RefundStatus = "Pending Approval"
    reason: str
    approvedBy: Optional[str] = None


class TicketMessage(BaseModel):
    id: str
    sender: Literal["user", "agent"]
    senderName: str
    text: str
    timestamp: str
    status: MessageStatus = "sent"
    deliveredAt: Optional[str] = None
    readAt: Optional[str] = None
    imageUrl: Optional[str] = None
    imageName: Optional[str] = None


class InternalNote(BaseModel):
    id: str
    author: str
    authorRole: str = "Admin"
    text: str
    timestamp: str


class ResolutionEvent(BaseModel):
    id: str
    action: str
    actor: str
    timestamp: str
    details: str
    type: Literal["creation", "assignment", "note", "status_change", "refund", "reply"]


class CreateTicketRequest(BaseModel):
    subject: str = Field(..., min_length=3, max_length=200)
    description: str = Field(..., min_length=5, max_length=5000)
    category: TicketCategory = "General Complaint"
    priority: TicketPriority = "Medium"
    relatedFeature: Optional[str] = None
    businessName: Optional[str] = None
    businessTier: Literal["Enterprise", "Pro", "Growth", "Starter"] = "Starter"
    customerPhone: Optional[str] = None
    refund: Optional[RefundDetails] = None


class SendMessageRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=5000)
    imageUrl: Optional[str] = None
    imageName: Optional[str] = None


class UpdateUserTicketStatusRequest(BaseModel):
    status: Literal["Open", "Closed"]


class RateTicketRequest(BaseModel):
    rating: int = Field(..., ge=1, le=5)


class AdminUpdateTicketRequest(BaseModel):
    status: Optional[TicketStatus] = None
    priority: Optional[TicketPriority] = None
    category: Optional[TicketCategory] = None
    assignedTo: Optional[TicketAssignee] = None


class AdminReplyRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=5000)
    status: Optional[TicketStatus] = None
    imageUrl: Optional[str] = None
    imageName: Optional[str] = None


class AddInternalNoteRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=3000)


class AdminRefundActionRequest(BaseModel):
    status: Literal["Approved", "Rejected", "Processed"]
    note: Optional[str] = None


class TicketResponse(BaseModel):
    id: str
    ticketNumber: str
    userId: str
    customerName: str
    customerEmail: str
    customerPhone: Optional[str] = None
    customerAvatar: Optional[str] = None
    businessName: Optional[str] = None
    businessTier: str = "Starter"
    category: str
    relatedFeature: Optional[str] = None
    priority: str
    status: str
    subject: str
    description: str
    assignedTo: Optional[TicketAssignee] = None
    refund: Optional[RefundDetails] = None
    messages: List[TicketMessage] = Field(default_factory=list)
    internalNotes: List[InternalNote] = Field(default_factory=list)
    resolutionHistory: List[ResolutionEvent] = Field(default_factory=list)
    rating: Optional[int] = None
    slaDeadline: str
    isSlaBreached: bool = False
    createdAt: str
    lastActivity: str


class SupportStatsResponse(BaseModel):
    total: int
    open: int
    inProgress: int
    pendingMerchant: int
    resolved: int
    closed: int
    slaBreached: int
    refundPending: int
    averageRating: Optional[float] = None
