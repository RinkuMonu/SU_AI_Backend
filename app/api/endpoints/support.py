"""Unified Support Center REST endpoints shared across Business, Influencer, and Admin accounts."""

from typing import Optional
from fastapi import APIRouter, Body, Depends, File, Query, UploadFile, status

from app.core.security import CurrentUser, get_current_user
from app.schemas.support import (
    SupportConversationCreate,
    SupportMessageCreate,
    SupportReopenPayload,
    SupportResolvePayload,
)
from app.services.support_service import SupportService

router = APIRouter(tags=["Support Center"])


@router.post("/conversations", status_code=status.HTTP_201_CREATED)
async def create_support_conversation(
    payload: SupportConversationCreate,
    current_user: CurrentUser = Depends(get_current_user),
):
    conv = await SupportService.create_conversation(
        user_id=str(current_user.id),
        raw_role=getattr(current_user, "role", None),
        payload=payload.model_dump(),
    )
    return {"success": True, "message": "Support query submitted", "data": conv}


@router.get("/conversations")
async def list_support_conversations(
    status_filter: Optional[str] = Query(None, alias="status"),
    role: Optional[str] = Query(None, description="Admin-only filter: business or influencer"),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=50),
    current_user: CurrentUser = Depends(get_current_user),
):
    res = await SupportService.list_conversations(
        user_id=str(current_user.id),
        raw_role=getattr(current_user, "role", None),
        status_filter=status_filter,
        role_filter=role,
        search=search,
        page=page,
        limit=limit,
    )
    return {"success": True, "data": res["items"], **res}


@router.get("/conversations/{conversation_id}")
async def get_support_conversation_detail(
    conversation_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    conv = await SupportService.get_conversation(
        conversation_id=conversation_id,
        user_id=str(current_user.id),
        raw_role=getattr(current_user, "role", None),
    )
    return {"success": True, "data": conv}


@router.post("/conversations/{conversation_id}/messages")
async def send_support_message(
    conversation_id: str,
    payload: SupportMessageCreate,
    current_user: CurrentUser = Depends(get_current_user),
):
    msg = await SupportService.send_message(
        conversation_id=conversation_id,
        user_id=str(current_user.id),
        raw_role=getattr(current_user, "role", None),
        payload=payload.model_dump(),
    )
    return {"success": True, "data": msg}


@router.post("/conversations/{conversation_id}/attachments/upload")
async def upload_support_attachment(
    conversation_id: str,
    file: UploadFile = File(...),
    current_user: CurrentUser = Depends(get_current_user),
):
    att = await SupportService.upload_attachment(
        conversation_id=conversation_id,
        user_id=str(current_user.id),
        raw_role=getattr(current_user, "role", None),
        file=file,
    )
    return {"success": True, "data": att}


@router.patch("/conversations/{conversation_id}/resolve")
@router.post("/conversations/{conversation_id}/resolve")
async def resolve_support_conversation(
    conversation_id: str,
    payload: Optional[SupportResolvePayload] = Body(default=None),
    current_user: CurrentUser = Depends(get_current_user),
):
    conv = await SupportService.resolve_conversation(
        conversation_id=conversation_id,
        user_id=str(current_user.id),
        raw_role=getattr(current_user, "role", None),
        rating=payload.rating if payload else None,
        feedback=payload.feedback if payload else None,
    )
    return {"success": True, "message": "Support query marked as resolved", "data": conv}


@router.patch("/conversations/{conversation_id}/reopen")
@router.post("/conversations/{conversation_id}/reopen")
async def reopen_support_conversation(
    conversation_id: str,
    payload: Optional[SupportReopenPayload] = Body(default=None),
    current_user: CurrentUser = Depends(get_current_user),
):
    conv = await SupportService.reopen_conversation(
        conversation_id=conversation_id,
        user_id=str(current_user.id),
        raw_role=getattr(current_user, "role", None),
        reason=payload.reason if payload else None,
    )
    return {"success": True, "message": "Support conversation reopened", "data": conv}

