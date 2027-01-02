from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.core.database import get_database
from app.core.security import CurrentUser, get_current_user
from app.services.team_service import TeamService
from app.services.credit_service import CreditService

router = APIRouter(prefix="/team", tags=["Business Team"])


class AddTeamMemberRequest(BaseModel):
    phone: str = Field(..., min_length=10, max_length=20)
    name: str = Field(default="Employee", max_length=80)
    allocated_credits: int = Field(..., ge=0, le=1000000)
    can_publish: bool = False
    allowed_brand_kit_ids: Optional[List[str]] = None


class UpdateTeamMemberRequest(BaseModel):
    allocated_credits: Optional[int] = Field(default=None, ge=0, le=1000000)
    add_credits: Optional[int] = Field(default=None, ge=1, le=1000000)
    status: Optional[str] = None
    can_publish: Optional[bool] = None
    allowed_brand_kit_ids: Optional[List[str]] = None


class RespondInviteRequest(BaseModel):
    accept: bool


class JoinByPhoneRequest(BaseModel):
    phone: str = Field(..., min_length=10, max_length=20)


def _require_owner(current_user: CurrentUser) -> str:
    if current_user.get("is_team_member"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the Business Owner can manage team members.",
        )
    return str(current_user["id"])


@router.get("/workspace")
async def get_my_workspace(
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database),
):
    """Returns active workspace context (owner vs employee, brand name, and credit limits)."""
    is_member = bool(current_user.get("is_team_member"))
    owner_id = str(current_user.get("workspace_owner_id") or current_user["id"])
    owner_brand = await TeamService.get_owner_brand_name(db, owner_id)
    sub = await CreditService.get_or_create_subscription(db, owner_id)
    owner_remaining = int(sub.get("credits_remaining") or 0)
    pending_invite = None
    if not is_member:
        pending_invite = await TeamService.get_pending_invite_for_user(
            db, str(current_user["id"]), current_user.get("phone_number")
        )

    if is_member:
        alloc = int(current_user.get("team_allocated_credits") or 0)
        used = int(current_user.get("team_used_credits") or 0)
        rem = min(max(0, alloc - used), owner_remaining)
        return {
            "success": True,
            "is_team_member": True,
            "role": current_user.get("team_role", "employee"),
            "workspace_owner_id": owner_id,
            "brand_name": owner_brand,
            "can_edit_brand_kit": False,
            "can_manage_billing": False,
            "can_manage_team": False,
            "can_publish": bool(current_user.get("can_publish", False)),
            "allowed_brand_kit_ids": current_user.get("allowed_brand_kit_ids") or [],
            "allocated_credits": alloc,
            "used_credits": used,
            "remaining_credits": rem,
            "low_credit_warning": alloc > 0 and rem <= max(5, int(alloc * 0.2)),
            "pending_invite": None,
        }

    return {
        "success": True,
        "is_team_member": False,
        "role": "owner",
        "workspace_owner_id": owner_id,
        "brand_name": owner_brand,
        "can_edit_brand_kit": True,
        "can_manage_billing": True,
        "can_manage_team": True,
        "can_publish": True,
        "allocated_credits": owner_remaining,
        "used_credits": 0,
        "remaining_credits": owner_remaining,
        "low_credit_warning": False,
        "pending_invite": pending_invite,
    }


@router.post("/invites/{invite_id}/respond")
async def respond_to_team_invite(
    invite_id: str,
    payload: RespondInviteRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database),
):
    res = await TeamService.respond_to_invite(
        db,
        user_id=str(current_user["id"]),
        phone_number=current_user.get("phone_number"),
        invite_id=invite_id,
        accept=payload.accept,
    )
    return {"success": True, **res}


@router.post("/leave")
async def leave_current_team(
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database),
):
    left = await TeamService.leave_team(db, str(current_user["id"]))
    return {"success": True, "left": left}


@router.post("/join-by-phone")
async def join_team_by_phone(
    payload: JoinByPhoneRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database),
):
    res = await TeamService.join_by_phone(db, str(current_user["id"]), payload.phone)
    return {"success": True, **res}


@router.get("/members")
async def list_team_members(
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database),
):
    owner_id = _require_owner(current_user)
    data = await TeamService.list_team(db, owner_id)
    return {"success": True, **data}


@router.post("/members")
async def add_team_member(
    payload: AddTeamMemberRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database),
):
    owner_id = _require_owner(current_user)
    member = await TeamService.add_member(
        db,
        owner_id=owner_id,
        phone=payload.phone,
        name=payload.name,
        allocated_credits=payload.allocated_credits,
        can_publish=payload.can_publish,
        allowed_brand_kit_ids=payload.allowed_brand_kit_ids,
    )
    return {"success": True, "member": member}


@router.patch("/members/{member_id}")
async def update_team_member(
    member_id: str,
    payload: UpdateTeamMemberRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database),
):
    owner_id = _require_owner(current_user)
    member = await TeamService.update_member(
        db,
        owner_id=owner_id,
        member_id=member_id,
        allocated_credits=payload.allocated_credits,
        add_credits=payload.add_credits,
        member_status=payload.status,
        can_publish=payload.can_publish,
        allowed_brand_kit_ids=payload.allowed_brand_kit_ids,
    )
    return {"success": True, "member": member}


@router.delete("/members/{member_id}")
async def delete_team_member(
    member_id: str,
    current_user: CurrentUser = Depends(get_current_user),
    db=Depends(get_database),
):
    owner_id = _require_owner(current_user)
    deleted = await TeamService.remove_member(db, owner_id, member_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Team member not found")
    return {"success": True}
