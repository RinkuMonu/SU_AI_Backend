"""FastAPI endpoints for the Support System (User & Admin)."""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, Query, status

from app.core.security import CurrentUser, get_current_user, require_admin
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
from tools.support.services.support_service import SupportService

router = APIRouter(prefix="/api/v1/support", tags=["Support System"])


# ---------------------------------------------------------------------------
# User Endpoints (SU_AI_Frontend)
# ---------------------------------------------------------------------------


@router.post(
    "/tickets",
    response_model=TicketResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new support ticket",
)
async def create_support_ticket(
    payload: CreateTicketRequest,
    current_user: CurrentUser = Depends(get_current_user),
):
    """Create a support ticket for the authenticated user."""
    return await SupportService.create_ticket(payload, current_user)


@router.get(
    "/tickets",
    response_model=List[TicketResponse],
    summary="List current user's support tickets",
)
async def list_my_support_tickets(
    status_filter: Optional[str] = Query(None, alias="status"),
    search: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(get_current_user),
):
    """List support tickets belonging to the authenticated user."""
    return await SupportService.list_user_tickets(
        current_user=current_user,
        status_filter=status_filter,
        search=search,
    )


@router.get(
    "/tickets/{ticket_id}",
    response_model=TicketResponse,
    summary="Get support ticket details",
)
async def get_my_support_ticket(
    ticket_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    """Fetch a single support ticket (owner or admin)."""
    return await SupportService.get_user_ticket(ticket_id, current_user)


@router.post(
    "/tickets/{ticket_id}/messages",
    response_model=TicketResponse,
    summary="Send a message on a support ticket",
)
async def send_support_message(
    ticket_id: str,
    payload: SendMessageRequest,
    current_user: CurrentUser = Depends(get_current_user),
):
    """Append a customer message to an existing support ticket."""
    return await SupportService.add_user_message(ticket_id, payload, current_user)


@router.patch(
    "/tickets/{ticket_id}/read",
    response_model=TicketResponse,
    summary="Mark agent messages on a ticket as read by the user",
)
async def mark_ticket_messages_read(
    ticket_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    """Mark all agent messages on this ticket as read."""
    return await SupportService.mark_messages_read(ticket_id, current_user)


@router.patch(
    "/tickets/{ticket_id}/status",
    response_model=TicketResponse,
    summary="Close or reopen a user's own ticket",
)
async def update_my_ticket_status(
    ticket_id: str,
    payload: UpdateUserTicketStatusRequest,
    current_user: CurrentUser = Depends(get_current_user),
):
    """Allow the ticket owner to close or reopen their ticket."""
    return await SupportService.update_user_ticket_status(ticket_id, payload, current_user)



@router.post(
    "/tickets/{ticket_id}/rate",
    response_model=TicketResponse,
    summary="Rate a resolved support ticket",
)
async def rate_support_ticket(
    ticket_id: str,
    payload: RateTicketRequest,
    current_user: CurrentUser = Depends(get_current_user),
):
    """Submit a 1-5 satisfaction rating for a support ticket."""
    return await SupportService.rate_ticket(ticket_id, payload, current_user)


# ---------------------------------------------------------------------------
# Admin Endpoints (dhandagrow_admin)
# ---------------------------------------------------------------------------


@router.get(
    "/admin/stats",
    response_model=SupportStatsResponse,
    summary="Get support KPIs for admin dashboard",
)
async def get_admin_support_stats(
    current_user: CurrentUser = Depends(require_admin),
):
    """Return aggregate ticket counts, SLA breaches, and average rating."""
    return await SupportService.get_admin_stats()


@router.get(
    "/admin/tickets",
    response_model=List[TicketResponse],
    summary="List all support tickets (admin)",
)
async def list_all_support_tickets(
    status_filter: Optional[str] = Query(None, alias="status"),
    priority: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    sla_breached: Optional[bool] = Query(None),
    limit: int = Query(200, ge=1, le=500),
    current_user: CurrentUser = Depends(require_admin),
):
    """List all support tickets with optional filters."""
    return await SupportService.list_admin_tickets(
        status_filter=status_filter,
        priority_filter=priority,
        category_filter=category,
        search=search,
        sla_breached=sla_breached,
        limit=limit,
    )


@router.get(
    "/admin/tickets/{ticket_id}",
    response_model=TicketResponse,
    summary="Get full support ticket details (admin)",
)
async def get_admin_support_ticket(
    ticket_id: str,
    current_user: CurrentUser = Depends(require_admin),
):
    """Fetch full ticket details including internal notes and resolution history."""
    return await SupportService.get_admin_ticket(ticket_id)


@router.patch(
    "/admin/tickets/{ticket_id}",
    response_model=TicketResponse,
    summary="Update ticket status, priority, category, or assignee (admin)",
)
async def update_admin_support_ticket(
    ticket_id: str,
    payload: AdminUpdateTicketRequest,
    current_user: CurrentUser = Depends(require_admin),
):
    """Update ticket metadata and record resolution history."""
    return await SupportService.admin_update_ticket(ticket_id, payload, current_user)
    return await SupportService.admin_update_ticket(ticket_id , payload , current_user  )

@router.post(
    "/admin/tickets/{ticket_id}/reply",
    response_model=TicketResponse,
    summary="Send an admin/agent reply on a ticket",
)
async def reply_admin_support_ticket(
    ticket_id: str,
    payload: AdminReplyRequest,
    current_user: CurrentUser = Depends(require_admin),
):
    """Post an agent reply visible to the customer."""
    return await SupportService.admin_reply_ticket(ticket_id, payload, current_user)


@router.patch(
    "/admin/tickets/{ticket_id}/read",
    response_model=TicketResponse,
    summary="Mark user messages on a ticket as read by admin",
)
async def admin_mark_ticket_messages_read(
    ticket_id: str,
    current_user: CurrentUser = Depends(require_admin),
):
    """Mark all customer messages on this ticket as read."""
    return await SupportService.admin_mark_messages_read(ticket_id)


@router.post(
    "/admin/tickets/{ticket_id}/notes",
    response_model=TicketResponse,
    summary="Add an internal admin note to a ticket",
)
async def add_admin_internal_note(
    ticket_id: str,
    payload: AddInternalNoteRequest,
    current_user: CurrentUser = Depends(require_admin),
):
    """Add an internal note visible only to admins."""
    return await SupportService.admin_add_internal_note(ticket_id, payload, current_user)


@router.patch(
    "/admin/tickets/{ticket_id}/refund",
    response_model=TicketResponse,
    summary="Approve, reject, or process a ticket refund request (admin)",
)
async def update_admin_ticket_refund(
    ticket_id: str,
    payload: AdminRefundActionRequest,
    current_user: CurrentUser = Depends(require_admin),
):
    """Update the refund status on a support ticket."""
    return await SupportService.admin_update_refund(ticket_id, payload, current_user)


@router.delete(
    "/admin/tickets/{ticket_id}",
    summary="Delete a support ticket (admin)",
)
async def delete_admin_support_ticket(
    ticket_id: str,
    current_user: CurrentUser = Depends(require_admin),
):
    """Permanently delete a support ticket."""
    return await SupportService.admin_delete_ticket(ticket_id)
