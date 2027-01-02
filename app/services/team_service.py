import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from bson import ObjectId
from fastapi import HTTPException, status

from app.services.credit_service import CreditService


def normalize_phone_10(phone: Optional[str]) -> str:
    """Extracts last 10 digits from Indian/international phone strings for consistent matching."""
    digits = re.sub(r"\D", "", str(phone or ""))
    if len(digits) >= 10:
        return digits[-10:]
    return digits


class TeamService:
    """Manages Business Owner -> Employee team members, phone-based invites, and shared credit allocations."""

    @staticmethod
    async def get_active_or_pending_membership(
        db, user_id: str, phone_number: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Finds active membership by member_user_id or normalized 10-digit phone.
        Auto-activates a pending invite when the invited employee logs in.
        """
        uid = str(user_id)
        norm_phone = normalize_phone_10(phone_number)

        doc = await db["team_members"].find_one(
            {"member_user_id": uid, "status": {"$in": ["active", "paused"]}}
        )
        if not doc and len(norm_phone) == 10:
            doc = await db["team_members"].find_one(
                {"phone_normalized": norm_phone, "status": {"$in": ["pending", "active", "paused"]}}
            )

        if not doc:
            return None

        if doc.get("status") == "pending":
            await db["team_members"].update_one(
                {"_id": doc["_id"]},
                {
                    "$set": {
                        "status": "active",
                        "member_user_id": uid,
                        "joined_at": datetime.now(timezone.utc),
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
            )
            doc["status"] = "active"
            doc["member_user_id"] = uid

        if doc.get("status") != "active":
            return None
        return doc

    @staticmethod
    async def get_owner_brand_name(db, owner_id: str) -> str:
        biz = await db["businesses"].find_one(
            {"$or": [{"ownerId": owner_id}, {"owner_id": owner_id}, {"user_id": owner_id}, {"userId": owner_id}]},
            {"name": 1, "businessName": 1, "business_name": 1},
        )
        if biz:
            name = biz.get("name") or biz.get("businessName") or biz.get("business_name")
            if name:
                return str(name)
        kit = await db["brand_kits"].find_one(
            {"$or": [{"owner_id": owner_id}, {"user_id": owner_id}]},
            {"business_name": 1, "brand_name": 1},
        )
        if kit:
            name = kit.get("business_name") or kit.get("brand_name")
            if name:
                return str(name)
        return "Business Workspace"

    @staticmethod
    async def list_team(db, owner_id: str) -> Dict[str, Any]:
        sub = await CreditService.get_or_create_subscription(db, owner_id)
        owner_credits = int(sub.get("credits_remaining") or 0)
        owner_plan = str(sub.get("plan") or "FREE")

        cursor = db["team_members"].find(
            {"owner_user_id": owner_id, "status": {"$ne": "removed"}}
        ).sort("created_at", -1)
        docs = await cursor.to_list(length=50)

        members: List[Dict[str, Any]] = []
        for d in docs:
            alloc = int(d.get("allocated_credits") or 0)
            used = int(d.get("used_credits") or 0)
            rem = min(max(0, alloc - used), owner_credits)
            members.append({
                "id": str(d["_id"]),
                "owner_user_id": d.get("owner_user_id"),
                "member_user_id": d.get("member_user_id"),
                "name": d.get("name") or "Employee",
                "phone": d.get("phone_normalized") or d.get("phone_raw") or "",
                "role": d.get("role", "employee"),
                "status": d.get("status", "pending"),
                "allocated_credits": alloc,
                "used_credits": used,
                "remaining_credits": rem,
                "can_publish": bool(d.get("can_publish", False)),
                "allowed_brand_kit_ids": [str(x) for x in (d.get("allowed_brand_kit_ids") or []) if x],
                "created_at": d.get("created_at").isoformat() if d.get("created_at") else None,
            })

        return {
            "owner_credits_remaining": owner_credits,
            "owner_plan": owner_plan,
            "members": members,
        }

    @staticmethod
    async def add_member(
        db,
        owner_id: str,
        phone: str,
        name: str,
        allocated_credits: int,
        can_publish: bool = False,
        allowed_brand_kit_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        norm_phone = normalize_phone_10(phone)
        if len(norm_phone) != 10:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please enter a valid 10-digit phone number.",
            )
        if allocated_credits < 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Allocated credits cannot be negative.",
            )

        sub = await CreditService.get_or_create_subscription(db, owner_id)
        owner_credits = int(sub.get("credits_remaining") or 0)
        already_allocated = await TeamService._get_total_allocated_remaining(db, owner_id)
        if already_allocated + allocated_credits > owner_credits:
            free_to_alloc = max(0, owner_credits - already_allocated)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot allocate {allocated_credits} credits. Only {free_to_alloc} unallocated credits left in your pool ({owner_credits} total, {already_allocated} already allocated).",
            )

        # Prevent adding owner's own phone
        if ObjectId.is_valid(owner_id):
            owner_doc = await db["users"].find_one({"_id": ObjectId(owner_id)}, {"phone_number": 1})
            if owner_doc and normalize_phone_10(owner_doc.get("phone_number")) == norm_phone:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="You cannot add your own phone number as an employee.",
                )

        existing_other = await db["team_members"].find_one(
            {
                "phone_normalized": norm_phone,
                "status": {"$in": ["pending", "invited", "active", "paused"]},
            }
        )
        if existing_other:
            if existing_other.get("owner_user_id") == owner_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="This phone number is already in your team.",
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This employee is already invited or active in another business team.",
            )

        # Check if a user with this phone already exists
        matched_user = await db["users"].find_one(
            {"phone_number": {"$regex": f"{norm_phone}$"}},
            {"_id": 1, "name": 1, "fullName": 1},
        )
        member_uid = str(matched_user["_id"]) if matched_user else None

        # Own Team Guard: if target user already has employees under them, they cannot join another team
        if member_uid:
            owns_team = await db["team_members"].find_one(
                {"owner_user_id": member_uid, "status": {"$in": ["pending", "invited", "active", "paused"]}}
            )
            if owns_team:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="This user manages their own active team and cannot be added as an employee.",
                )

        # Existing registered users get an invite notification to Accept/Decline; new phones auto-activate on first login
        member_status = "invited" if member_uid else "pending"
        display_name = (name or "").strip() or (
            (matched_user.get("fullName") or matched_user.get("name")) if matched_user else "Employee"
        )

        now = datetime.now(timezone.utc)
        doc = {
            "owner_user_id": owner_id,
            "member_user_id": member_uid,
            "phone_raw": phone.strip(),
            "phone_normalized": norm_phone,
            "name": display_name,
            "role": "employee",
            "status": member_status,
            "allocated_credits": int(allocated_credits),
            "used_credits": 0,
            "can_publish": bool(can_publish),
            "allowed_brand_kit_ids": [str(x) for x in (allowed_brand_kit_ids or []) if x],
            "created_at": now,
            "updated_at": now,
        }
        res = await db["team_members"].insert_one(doc)

        if member_uid:
            try:
                from app.services.notification_helper import notify_user
                owner_brand = await TeamService.get_owner_brand_name(db, owner_id)
                await notify_user(
                    user_id=member_uid,
                    notif_type="team_invite",
                    title="Team Invitation",
                    message=f"{owner_brand} invited you to join their team ({allocated_credits} AI Credits). Open My Team to Accept or Decline.",
                    action_url="/team",
                    db=db,
                )
            except Exception:
                pass

        return {
            "id": str(res.inserted_id),
            "name": display_name,
            "phone": norm_phone,
            "status": member_status,
            "allocated_credits": int(allocated_credits),
            "used_credits": 0,
            "remaining_credits": min(int(allocated_credits), owner_credits),
            "can_publish": bool(can_publish),
            "allowed_brand_kit_ids": [str(x) for x in (allowed_brand_kit_ids or []) if x],
        }

    @staticmethod
    async def get_pending_invite_for_user(
        db, user_id: str, phone_number: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        uid = str(user_id)
        norm_phone = normalize_phone_10(phone_number)
        or_clauses: List[Dict[str, Any]] = [{"member_user_id": uid}]
        if len(norm_phone) == 10:
            or_clauses.append({"phone_normalized": norm_phone})
        doc = await db["team_members"].find_one({"$or": or_clauses, "status": "invited"})
        if not doc:
            return None
        owner_brand = await TeamService.get_owner_brand_name(db, str(doc["owner_user_id"]))
        return {
            "id": str(doc["_id"]),
            "owner_user_id": str(doc["owner_user_id"]),
            "brand_name": owner_brand,
            "allocated_credits": int(doc.get("allocated_credits") or 0),
            "can_publish": bool(doc.get("can_publish", False)),
        }

    @staticmethod
    async def respond_to_invite(
        db, user_id: str, phone_number: Optional[str], invite_id: str, accept: bool
    ) -> Dict[str, Any]:
        if not ObjectId.is_valid(invite_id):
            raise HTTPException(status_code=400, detail="Invalid invite ID")
        uid = str(user_id)
        norm_phone = normalize_phone_10(phone_number)
        doc = await db["team_members"].find_one({"_id": ObjectId(invite_id), "status": "invited"})
        if not doc:
            raise HTTPException(status_code=404, detail="Team invitation not found or already handled.")
        matches_user = (doc.get("member_user_id") == uid) or (
            len(norm_phone) == 10 and doc.get("phone_normalized") == norm_phone
        )
        if not matches_user:
            raise HTTPException(status_code=403, detail="This invitation does not belong to your account.")

        if accept:
            owns_team = await db["team_members"].find_one(
                {"owner_user_id": uid, "status": {"$in": ["pending", "invited", "active", "paused"]}}
            )
            if owns_team:
                raise HTTPException(
                    status_code=400,
                    detail="Please remove your own team members before joining another team.",
                )
            now = datetime.now(timezone.utc)
            await db["team_members"].update_one(
                {"_id": doc["_id"]},
                {"$set": {"status": "active", "member_user_id": uid, "joined_at": now, "updated_at": now}},
            )
            return {"status": "active", "accepted": True}

        await db["team_members"].update_one(
            {"_id": doc["_id"]},
            {"$set": {"status": "declined", "updated_at": datetime.now(timezone.utc)}},
        )
        return {"status": "declined", "accepted": False}

    @staticmethod
    async def _get_total_allocated_remaining(
        db, owner_id: str, exclude_member_id: Optional[str] = None
    ) -> int:
        query: Dict[str, Any] = {
            "owner_user_id": owner_id,
            "status": {"$in": ["pending", "invited", "active", "paused"]},
        }
        if exclude_member_id and ObjectId.is_valid(exclude_member_id):
            query["_id"] = {"$ne": ObjectId(exclude_member_id)}
        docs = await db["team_members"].find(
            query, {"allocated_credits": 1, "used_credits": 1}
        ).to_list(length=100)
        return sum(max(0, int(d.get("allocated_credits") or 0) - int(d.get("used_credits") or 0)) for d in docs)

    @staticmethod
    async def join_by_phone(db, user_id: str, phone: str) -> Dict[str, Any]:
        norm_phone = normalize_phone_10(phone)
        if len(norm_phone) != 10:
            raise HTTPException(status_code=400, detail="Please enter a valid 10-digit phone number.")
        uid = str(user_id)
        owns_team = await db["team_members"].find_one(
            {"owner_user_id": uid, "status": {"$in": ["pending", "invited", "active", "paused"]}}
        )
        if owns_team:
            raise HTTPException(
                status_code=400,
                detail="Please remove your own team members before joining another team.",
            )
        doc = await db["team_members"].find_one(
            {"phone_normalized": norm_phone, "status": {"$in": ["pending", "invited"]}}
        )
        if not doc:
            raise HTTPException(
                status_code=404,
                detail="No pending team invitation found for this phone number.",
            )
        now = datetime.now(timezone.utc)
        await db["team_members"].update_one(
            {"_id": doc["_id"]},
            {"$set": {"status": "active", "member_user_id": uid, "joined_at": now, "updated_at": now}},
        )
        if ObjectId.is_valid(uid):
            await db["users"].update_one(
                {"_id": ObjectId(uid), "$or": [{"phone_number": None}, {"phone_number": ""}]},
                {"$set": {"phone_number": norm_phone}},
            )
        owner_brand = await TeamService.get_owner_brand_name(db, str(doc["owner_user_id"]))
        return {"joined": True, "brand_name": owner_brand}

    @staticmethod
    async def leave_team(db, user_id: str) -> bool:
        res = await db["team_members"].update_many(
            {"member_user_id": str(user_id), "status": {"$in": ["active", "paused"]}},
            {"$set": {"status": "removed", "updated_at": datetime.now(timezone.utc)}},
        )
        return res.modified_count > 0

    @staticmethod
    async def update_member(
        db,
        owner_id: str,
        member_id: str,
        allocated_credits: Optional[int] = None,
        add_credits: Optional[int] = None,
        member_status: Optional[str] = None,
        can_publish: Optional[bool] = None,
        allowed_brand_kit_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        if not ObjectId.is_valid(member_id):
            raise HTTPException(status_code=400, detail="Invalid member ID")

        doc = await db["team_members"].find_one(
            {"_id": ObjectId(member_id), "owner_user_id": owner_id, "status": {"$ne": "removed"}}
        )
        if not doc:
            raise HTTPException(status_code=404, detail="Team member not found")

        updates: Dict[str, Any] = {"updated_at": datetime.now(timezone.utc)}
        sub = await CreditService.get_or_create_subscription(db, owner_id)
        owner_credits = int(sub.get("credits_remaining") or 0)

        current_alloc = int(doc.get("allocated_credits") or 0)
        current_used = int(doc.get("used_credits") or 0)
        other_allocated = await TeamService._get_total_allocated_remaining(db, owner_id, exclude_member_id=member_id)

        if add_credits is not None and add_credits > 0:
            new_alloc = current_alloc + int(add_credits)
            new_rem = max(0, new_alloc - current_used)
            if other_allocated + new_rem > owner_credits:
                free_to_alloc = max(0, owner_credits - other_allocated - max(0, current_alloc - current_used))
                raise HTTPException(
                    status_code=400,
                    detail=f"Cannot top up. Only {free_to_alloc} unallocated credits left in your pool.",
                )
            updates["allocated_credits"] = new_alloc
        elif allocated_credits is not None:
            if allocated_credits < current_used:
                raise HTTPException(
                    status_code=400,
                    detail=f"Allocation cannot be less than already used credits ({current_used}).",
                )
            new_rem = max(0, allocated_credits - current_used)
            if other_allocated + new_rem > owner_credits:
                free_to_alloc = max(0, owner_credits - other_allocated)
                raise HTTPException(
                    status_code=400,
                    detail=f"Remaining allocation cannot exceed unallocated pool ({free_to_alloc} credits).",
                )
            updates["allocated_credits"] = int(allocated_credits)

        if member_status in ("active", "paused"):
            if member_status == "active" and not doc.get("member_user_id"):
                updates["status"] = "pending"
            else:
                updates["status"] = member_status

        if can_publish is not None:
            updates["can_publish"] = bool(can_publish)
        if allowed_brand_kit_ids is not None:
            updates["allowed_brand_kit_ids"] = [str(x) for x in allowed_brand_kit_ids if x]

        await db["team_members"].update_one({"_id": doc["_id"]}, {"$set": updates})
        updated = await db["team_members"].find_one({"_id": doc["_id"]})

        if member_status in ("active", "paused") and updated.get("member_user_id"):
            try:
                from app.services.notification_helper import notify_user
                owner_brand = await TeamService.get_owner_brand_name(db, owner_id)
                is_paused = member_status == "paused"
                await notify_user(
                    user_id=str(updated["member_user_id"]),
                    notif_type="team_status",
                    title="Team Access Paused" if is_paused else "Team Access Resumed",
                    message=(
                        f"Your access to {owner_brand}'s workspace was paused by the Business Owner."
                        if is_paused
                        else f"Your access to {owner_brand}'s workspace has been resumed."
                    ),
                    action_url="/team" if not is_paused else "/dashboard",
                    db=db,
                )
            except Exception:
                pass

        alloc = int(updated.get("allocated_credits") or 0)
        used = int(updated.get("used_credits") or 0)
        return {
            "id": str(updated["_id"]),
            "name": updated.get("name"),
            "phone": updated.get("phone_normalized"),
            "status": updated.get("status"),
            "allocated_credits": alloc,
            "used_credits": used,
            "remaining_credits": min(max(0, alloc - used), owner_credits),
            "can_publish": bool(updated.get("can_publish", False)),
            "allowed_brand_kit_ids": [str(x) for x in (updated.get("allowed_brand_kit_ids") or []) if x],
        }

    @staticmethod
    async def remove_member(db, owner_id: str, member_id: str) -> bool:
        if not ObjectId.is_valid(member_id):
            raise HTTPException(status_code=400, detail="Invalid member ID")
        existing = await db["team_members"].find_one(
            {"_id": ObjectId(member_id), "owner_user_id": owner_id, "status": {"$ne": "removed"}}
        )
        if not existing:
            return False
        res = await db["team_members"].update_one(
            {"_id": ObjectId(member_id), "owner_user_id": owner_id},
            {"$set": {"status": "removed", "updated_at": datetime.now(timezone.utc)}},
        )
        if res.matched_count > 0 and existing.get("member_user_id"):
            try:
                from app.services.notification_helper import notify_user
                owner_brand = await TeamService.get_owner_brand_name(db, owner_id)
                await notify_user(
                    user_id=str(existing["member_user_id"]),
                    notif_type="team_status",
                    title="Removed from Team",
                    message=f"You were removed from {owner_brand}'s team. Your personal account has been restored.",
                    action_url="/dashboard",
                    db=db,
                )
            except Exception:
                pass
        return res.matched_count > 0
