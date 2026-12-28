import json
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from app.core.security import get_current_user
from app.core.database import get_database
from app.services.agent_service import AgentService
import logging

router = APIRouter(prefix="/agent", tags=["UNI AI Agent"])
logger = logging.getLogger(__name__)
agent_service = AgentService()


def _extract_agent_uid(current_user) -> str:
    if isinstance(current_user, dict):
        return str(current_user.get("id") or current_user.get("_id") or "")
    return str(getattr(current_user, "id", ""))


class AttachmentPayload(BaseModel):
    type: str  # "image" | "document"
    name: str
    mime_type: Optional[str] = None
    data: str  # base64 data URL or raw text


class CommandRequest(BaseModel):
    command: str
    session_id: Optional[str] = None
    attachment: Optional[AttachmentPayload] = None


@router.post("/command")
async def execute_command(
    request: CommandRequest,
    current_user=Depends(get_current_user),
    db=Depends(get_database)
):
    """
    Receives a natural language command (Hindi/Hinglish/English),
    parses the intent with optional session history, routes it to the right AI service,
    and saves the turn in MongoDB.
    """
    user_id = _extract_agent_uid(current_user)
    if not user_id:
        return {"success": False, "message": "Unauthorized"}

    result = await agent_service.parse_and_execute(
        db, user_id, request.command, session_id=request.session_id
    )
    return result


@router.post("/command/stream")
async def execute_command_stream(
    request: CommandRequest,
    current_user=Depends(get_current_user),
    db=Depends(get_database)
):
    """Streams UNI AI response tokens over Server-Sent Events (SSE)."""
    user_id = _extract_agent_uid(current_user)
    if not user_id:
        raise HTTPException(status_code=401, detail="Unauthorized")

    attachment_dict = request.attachment.model_dump() if request.attachment else None

    async def event_generator():
        async for ev in agent_service.stream_and_execute(
            db, user_id, request.command, session_id=request.session_id, attachment=attachment_dict
        ):
            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/sessions")
async def list_agent_sessions(
    current_user=Depends(get_current_user),
    db=Depends(get_database)
):
    """Lists all saved UNI AI chat sessions for the current user."""
    user_id = _extract_agent_uid(current_user)
    if not user_id:
        raise HTTPException(status_code=401, detail="Unauthorized")
    sessions = await agent_service.get_sessions(db, user_id)
    return {"success": True, "sessions": sessions}


@router.get("/sessions/{session_id}")
async def get_agent_session_detail(
    session_id: str,
    current_user=Depends(get_current_user),
    db=Depends(get_database)
):
    """Retrieves full message history for a specific UNI AI chat session."""
    user_id = _extract_agent_uid(current_user)
    if not user_id:
        raise HTTPException(status_code=401, detail="Unauthorized")
    session = await agent_service.get_session_by_id(db, user_id, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return {"success": True, "session": session}


@router.delete("/sessions/{session_id}")
async def delete_agent_session(
    session_id: str,
    current_user=Depends(get_current_user),
    db=Depends(get_database)
):
    """Deletes a saved UNI AI chat session."""
    user_id = _extract_agent_uid(current_user)
    if not user_id:
        raise HTTPException(status_code=401, detail="Unauthorized")
    deleted = await agent_service.delete_session(db, user_id, session_id)
    return {"success": deleted}
