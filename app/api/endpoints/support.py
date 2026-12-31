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

import time
from collections import defaultdict, deque
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field
from app.services.ai_service import AIService

_HELP_RATE_BUCKET: dict[str, deque] = defaultdict(deque)

_LOCAL_HELP_FAQ = [
    (
        ("credit", "credits", "pricing", "cost"),
        "Har AI generation par fixed credits lagte hain (e.g., AI Post, AI Reel, Photoshoot). Aap apne Dashboard > Subscription > Credits mein remaining balance aur history dekh sakte hain.",
    ),
    (
        ("instagram", "connect instagram", "facebook"),
        "Instagram connect karne ke liye Dashboard > Social Platforms > Instagram par jayein, ensure karein aapka account Business/Creator hai aur Facebook Page se linked hai, phir Connect par click karein.",
    ),
    (
        ("reel", "create reel", "video"),
        "AI Reel banane ke liye Dashboard > Create Reel par jayein, apna product ya script prompt daalein, voiceover/language aur style chunein, aur Generate Reel par click karein.",
    ),
    (
        ("website", "domain", "site"),
        "AI Website banane ke liye Dashboard > Website Builder mein apni business details ya prompt daalein (Hindi, Hinglish, ya regional language mein bhi) aur live preview mein layout customize karein.",
    ),
]


class HelpAskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=500)

import time
from collections import defaultdict, deque
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field
from app.services.ai_service import AIService

_HELP_RATE_BUCKET: dict[str, deque] = defaultdict(deque)

_LOCAL_HELP_FAQ = [
    (("credit", "credits", "pricing", "cost"), "Har AI generation par fixed credits lagte hain (e.g., AI Post, AI Reel, Photoshoot). Aap apne Dashboard > Subscription > Credits mein remaining balance aur history dekh sakte hain."),
    (("instagram", "connect instagram", "facebook"), "Instagram connect karne ke liye Dashboard > Social Platforms > Instagram par jayein, ensure karein aapka account Business/Creator hai aur Facebook Page se linked hai, phir Connect par click karein."),
    (("reel", "create reel", "video"), "AI Reel banane ke liye Dashboard > Create Reel par jayein, apna product ya script prompt daalein, voiceover/language aur style chunein, aur Generate Reel par click karein."),
    (("website", "domain", "site"), "AI Website banane ke liye Dashboard > Website Builder mein apni business details ya prompt daalein (Hindi, Hinglish, ya regional language mein bhi) aur live preview mein layout customize karein."),
]


class HelpAskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=500)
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

@router.post("/ask-ai")
async def ask_help_uni_ai(payload: HelpAskRequest, request: Request):
    """Public low-cost Ask UNI AI endpoint for the Help Center page."""
    client_ip = request.client.host if request.client else "unknown"
    now = time.time()
    q_times = _HELP_RATE_BUCKET[client_ip]
    while q_times and now - q_times[0] > 60:
        q_times.popleft()
    if len(q_times) >= 15:
        raise HTTPException(status_code=429, detail="Too many requests. Please wait a minute and try again.")
    q_times.append(now)

    question = payload.question.strip()
    q_low = question.lower()

    # 1. Zero-cost local FAQ quick match
    for keywords, answer in _LOCAL_HELP_FAQ:
        if any(k in q_low for k in keywords) and len(q_low.split()) <= 9:
            return {"success": True, "answer": answer, "source": "faq_cache"}

    # 2. Low-token AI answer via AIService (gpt-4.1-mini)
    system_prompt = (
        "You are UNI AI, the Help Center assistant for DhandaGrow AI (India's AI marketing platform). "
        "Answer clearly in the same language as the user (English, Hindi, or Hinglish) in 3-5 short bullet points or sentences. "
        "Cover DhandaGrow features only: AI Post Maker, AI Reel Maker, AI Photoshoot, AI Website Builder, Brand Kit, "
        "Social Platforms (Instagram/Facebook/LinkedIn), Campaigns, Subscription & Credits. "
        "Never invent fake prices, phone numbers, or internal URLs. If unsure, advise contacting support@dhandagrow.com."
    )

    try:
        res = await AIService().generate_text_content(
            prompt=question,
            system_instruction=system_prompt,
            options={"temperature": 0.4, "max_tokens": 350},
        )
        return {"success": True, "answer": res.get("text", "").strip(), "source": "ai"}
    except Exception:
        return {
            "success": True,
            "answer": "Abhi AI assistant busy hai. Kripya neeche Popular Guides/FAQs dekhein ya support@dhandagrow.com par mail karein.",
            "source": "fallback",
        }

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


@router.post("/ask-ai")
async def ask_help_uni_ai(payload: HelpAskRequest, request: Request):
    """Public low-cost Ask UNI AI endpoint for the Help Center page."""
    import asyncio
    from app.core.database import get_database
    from app.services.prompt_cache import get_cached_prompt_response, save_cached_prompt_response

    client_ip = request.client.host if request.client else "unknown"
    now = time.time()
    q_times = _HELP_RATE_BUCKET[client_ip]
    while q_times and now - q_times[0] > 60:
        q_times.popleft()
    if len(q_times) >= 15:
        raise HTTPException(status_code=429, detail="Too many requests. Please wait a minute and try again.")
    q_times.append(now)

    question = payload.question.strip()
    q_low = question.lower()

    # 1. Zero-cost local FAQ quick match for common short queries
    for keywords, answer in _LOCAL_HELP_FAQ:
        if any(k in q_low for k in keywords) and len(q_low.split()) <= 9:
            return {"success": True, "answer": answer, "source": "faq_cache"}

    db = None
    try:
        db = await get_database()
    except Exception:
        db = None

    # 1b. Shared Prompt Cache check (RAM + MongoDB ai_prompt_cache)
    cached = await get_cached_prompt_response(db, question, language="Hinglish")
    if cached and cached.get("response"):
        return {"success": True, "answer": cached["response"], "source": "prompt_cache"}

    # 2. Low-token AI answer via AIService (gpt-4.1-mini)
    system_prompt = (
        "You are UNI AI, the Help Center assistant for DhandaGrow AI (India's AI marketing platform). "
        "Answer clearly in the same language as the user (English, Hindi, or Hinglish) in 3-5 short bullet points or sentences. "
        "Cover DhandaGrow features only: AI Post Maker, AI Reel Maker, AI Photoshoot, AI Website Builder, Brand Kit, "
        "Social Platforms (Instagram/Facebook/LinkedIn), Campaigns, Subscription & Credits. "
        "Never invent fake prices, phone numbers, or internal URLs. If unsure, advise contacting support@dhandagrow.com."
    )

    try:
        res = await AIService().generate_text_content(
            prompt=question,
            system_instruction=system_prompt,
            options={"temperature": 0.4, "max_tokens": 350},
        )
        ans_text = res.get("text", "").strip()
        if ans_text:
            asyncio.create_task(
                save_cached_prompt_response(db, question, ans_text, language="Hinglish")
            )
        return {"success": True, "answer": ans_text, "source": "ai"}
    except Exception:
        return {
            "success": True,
            "answer": "Abhi AI assistant busy hai. Kripya neeche Popular Guides/FAQs dekhein ya support@dhandagrow.com par mail karein.",
            "source": "fallback",
        }

