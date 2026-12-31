from datetime import datetime, timezone
from fastapi import HTTPException, status
from pymongo.collection import ReturnDocument
from bson import ObjectId
from app.core.billing_config import FEATURE_PRICING, NON_CREDIT_FEATURES, UNPRICED_FEATURES

class CreditService:
    @staticmethod
    async def _resolve_credit_actor(db, user_id: str):
        """Returns (billing_owner_id, active_team_member_doc_or_None)."""
        uid = str(user_id)
        member_doc = await db["team_members"].find_one(
            {"member_user_id": uid, "status": "active"}
        )
        if member_doc and member_doc.get("owner_user_id"):
            return str(member_doc["owner_user_id"]), member_doc
        return uid, None

    @staticmethod
    async def get_or_create_subscription(db, user_id: str):
        from app.services.subscription_service import SubscriptionService
        return await SubscriptionService.get_or_create_subscription(db, user_id)

    @staticmethod
    async def check_credits(db, user_id: str, action: str):
        """Check if user (and team allocation if employee) has enough credits without deducting. Raises 402 if not."""
        owner_id, member_doc = await CreditService._resolve_credit_actor(db, user_id)
        sub = await CreditService.get_or_create_subscription(db, owner_id)
        if action in NON_CREDIT_FEATURES:
            return True
        if action in UNPRICED_FEATURES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"CREDIT_COST_UNCONFIGURED: Credit pricing for '{action}' is not set yet.",
            )
        cost = FEATURE_PRICING.get(action, 1)

        if member_doc:
            alloc = int(member_doc.get("allocated_credits") or 0)
            used = int(member_doc.get("used_credits") or 0)
            if (alloc - used) < cost:
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail=f"INSUFFICIENT_CREDITS: Your team credit allocation has {max(0, alloc - used)} remaining (required {cost}). Ask your Business Owner to top up your credits.",
                )

        remaining = sub.get("credits_remaining", 0)
        if remaining < cost:
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail=f"INSUFFICIENT_CREDITS: Required {cost}, Remaining: {remaining}. Please upgrade your plan or purchase credit top-up.",
            )
        return True

    @staticmethod
    async def deduct_credits(db, user_id: str, action: str) -> dict:
        """Atomically deducts credits (from owner pool + employee allocation if team member) and logs transaction."""
        if action in NON_CREDIT_FEATURES:
            return {"success": True}
        if action in UNPRICED_FEATURES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"CREDIT_COST_UNCONFIGURED: Credit pricing for '{action}' is not set yet.",
            )
        cost = FEATURE_PRICING.get(action, 1)

        if cost == 0:
            return {"success": True}

        owner_id, member_doc = await CreditService._resolve_credit_actor(db, user_id)

        if member_doc:
            updated_member = await db["team_members"].find_one_and_update(
                {
                    "_id": member_doc["_id"],
                    "status": "active",
                    "$expr": {"$lte": [{"$add": ["$used_credits", cost]}, "$allocated_credits"]},
                },
                {
                    "$inc": {"used_credits": cost},
                    "$set": {"updated_at": datetime.now(timezone.utc)},
                },
                return_document=ReturnDocument.AFTER,
            )
            if not updated_member:
                alloc = int(member_doc.get("allocated_credits") or 0)
                used = int(member_doc.get("used_credits") or 0)
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail=f"INSUFFICIENT_CREDITS: Team allocation exhausted ({max(0, alloc - used)} left, required {cost}).",
                )

        # Ensure subscription exists
        await CreditService.get_or_create_subscription(db, owner_id)

        # Atomic deduction using $gte to prevent negative balance
        sub_collection = db["subscriptions"]
        updated_sub = await sub_collection.find_one_and_update(
            {
                "user_id": owner_id,
                "credits_remaining": {"$gte": cost},
            },
            {
                "$inc": {"credits_remaining": -cost},
                "$set": {"updated_at": datetime.now(timezone.utc)},
            },
            return_document=ReturnDocument.AFTER,
        )

        if not updated_sub:
            if member_doc:
                await db["team_members"].update_one(
                    {"_id": member_doc["_id"]},
                    {"$inc": {"used_credits": -cost}},
                )
            current = await sub_collection.find_one({"user_id": owner_id})
            remaining = current.get("credits_remaining", 0) if current else 0
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail=f"INSUFFICIENT_CREDITS: Required {cost}, Remaining {remaining}. Please upgrade your plan or purchase credit top-up.",
            )
            
        # Record transaction
        tx_collection = db["credit_transactions"]
        tx = {
            "user_id": owner_id,
            "used_by_user_id": str(user_id),
            "used_by_name": member_doc.get("name") if member_doc else None,
            "used_by_phone": member_doc.get("phone_normalized") if member_doc else None,
            "transaction_type": "deduction",
            "amount": cost,
            "feature": action,
            "balance_before": updated_sub["credits_remaining"] + cost,
            "balance_after": updated_sub["credits_remaining"],
            "created_at": datetime.now(timezone.utc)
        }
        await tx_collection.insert_one(tx)

        if updated_sub["credits_remaining"] <= 5:
            from app.services.notification_helper import notify_user
            day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            await notify_user(
                user_id=owner_id,
                notif_type="low_credits",
                title="Low Credits Alert",
                message=f"You have {updated_sub['credits_remaining']} AI credits remaining. Top up or upgrade your plan to continue creating.",
                action_url="/subscription",
                dedupe_key=f"low_credits_{day_key}",
                db=db,
            )

        if updated_sub is not None:
            updated_sub["success"] = True
        return updated_sub

    @staticmethod
    async def check_uni_ai_two_query_quota(db, user_id: str) -> bool:
        """Returns False only when this query is a 2nd-query billing turn and credits_remaining < 1."""
        owner_id, member_doc = await CreditService._resolve_credit_actor(db, user_id)
        sub = await CreditService.get_or_create_subscription(db, owner_id)
        owner_remaining = int(sub.get("credits_remaining") or 0)
        if member_doc:
            q_count = int(member_doc.get("uni_ai_query_count") or 0)
            emp_rem = max(0, int(member_doc.get("allocated_credits") or 0) - int(member_doc.get("used_credits") or 0))
            if (q_count + 1) % 2 == 0 and (emp_rem < 1 or owner_remaining < 1):
                return False
            return True
        q_count = int(sub.get("uni_ai_query_count") or 0)
        if (q_count + 1) % 2 == 0 and owner_remaining < 1:
            return False
        return True

    @staticmethod
    async def charge_uni_ai_two_query(db, user_id: str) -> dict:
        """Increments uni_ai_query_count and deducts 1 credit on every 2nd query."""
        owner_id, member_doc = await CreditService._resolve_credit_actor(db, user_id)
        await CreditService.get_or_create_subscription(db, owner_id)
        sub_collection = db["subscriptions"]

        if member_doc:
            updated_m = await db["team_members"].find_one_and_update(
                {"_id": member_doc["_id"]},
                {"$inc": {"uni_ai_query_count": 1}, "$set": {"updated_at": datetime.now(timezone.utc)}},
                return_document=ReturnDocument.AFTER,
            )
            q_count = int((updated_m or {}).get("uni_ai_query_count") or 1)
            if q_count % 2 != 0:
                return {"deducted": False, "query_count": q_count}
            billed_m = await db["team_members"].find_one_and_update(
                {
                    "_id": member_doc["_id"],
                    "$expr": {"$lte": [{"$add": ["$used_credits", 1]}, "$allocated_credits"]},
                },
                {"$inc": {"used_credits": 1}, "$set": {"updated_at": datetime.now(timezone.utc)}},
                return_document=ReturnDocument.AFTER,
            )
            if not billed_m:
                return {"deducted": False, "query_count": q_count}
        else:
            updated = await sub_collection.find_one_and_update(
                {"user_id": owner_id},
                {
                    "$inc": {"uni_ai_query_count": 1},
                    "$set": {"updated_at": datetime.now(timezone.utc)},
                },
                return_document=ReturnDocument.AFTER,
            )
            q_count = int((updated or {}).get("uni_ai_query_count") or 1)
            if q_count % 2 != 0:
                return {
                    "deducted": False,
                    "query_count": q_count,
                    "credits_remaining": int((updated or {}).get("credits_remaining") or 0),
                }

        billed = await sub_collection.find_one_and_update(
            {"user_id": owner_id, "credits_remaining": {"$gte": 1}},
            {
                "$inc": {"credits_remaining": -1},
                "$set": {"updated_at": datetime.now(timezone.utc)},
            },
            return_document=ReturnDocument.AFTER,
        )
        if not billed:
            if member_doc:
                await db["team_members"].update_one({"_id": member_doc["_id"]}, {"$inc": {"used_credits": -1}})
            return {"deducted": False, "query_count": q_count}

        await db["credit_transactions"].insert_one({
            "user_id": owner_id,
            "used_by_user_id": str(user_id),
            "used_by_name": member_doc.get("name") if member_doc else None,
            "used_by_phone": member_doc.get("phone_normalized") if member_doc else None,
            "transaction_type": "deduction",
            "amount": 1,
            "feature": "uni_ai_chat",
            "balance_before": billed["credits_remaining"] + 1,
            "balance_after": billed["credits_remaining"],
            "description": f"UNI AI 2-query charge (query #{q_count})",
            "created_at": datetime.now(timezone.utc),
        })
        return {
            "deducted": True,
            "query_count": q_count,
            "credits_remaining": int(billed["credits_remaining"]),
        }

    @staticmethod
    async def refund_credits(db, user_id: str, action: str, job_id: str = None) -> dict:
        """Refunds credits (e.g. if an async job fails right away). Idempotent if job_id provided."""
        cost = FEATURE_PRICING.get(action, 1)
        
        if cost == 0:
            return {"success": True}
            
        tx_collection = db["credit_transactions"]
        
        # Ensure idempotency
        if job_id:
            existing_refund = await tx_collection.find_one({
                "user_id": user_id,
                "transaction_type": "refund",
                "reference_id": job_id
            })
            if existing_refund:
                return {"success": True, "message": "Already refunded"}
            
        sub_collection = db["subscriptions"]
        updated_sub = await sub_collection.find_one_and_update(
            {"user_id": user_id},
            {
                "$inc": {"credits_remaining": cost},
                "$set": {"updated_at": datetime.now(timezone.utc)}
            },
            return_document=ReturnDocument.AFTER
        )
        
        if updated_sub:
            tx = {
                "user_id": user_id,
                "transaction_type": "refund",
                "amount": cost,
                "feature": action,
                "balance_before": updated_sub["credits_remaining"] - cost,
                "balance_after": updated_sub["credits_remaining"],
                "created_at": datetime.now(timezone.utc)
            }
            if job_id:
                tx["reference_id"] = job_id
                
            await tx_collection.insert_one(tx)
            
        return updated_sub

    @staticmethod
    async def grant_credits(db, user_id: str, amount: int, reason: str, reference_id: str = None) -> dict:
        """
        Atomically grants credits to a user and logs the transaction.
        Idempotent: If a grant with reference_id already exists, returns existing subscription without re-crediting.
        """
        if amount <= 0:
            return await CreditService.get_or_create_subscription(db, user_id)

        tx_col = db["credit_transactions"]
        if reference_id:
            existing_grant = await tx_col.find_one({
                "user_id": user_id,
                "transaction_type": "grant",
                "reference_id": reference_id
            })
            if existing_grant:
                return await CreditService.get_or_create_subscription(db, user_id)

        # Ensure base subscription exists
        await CreditService.get_or_create_subscription(db, user_id)
        
        now = datetime.now(timezone.utc)
        sub_col = db["subscriptions"]
        
        # Get current balance before
        sub_before = await sub_col.find_one({"user_id": user_id})
        balance_before = sub_before.get("credits_remaining", 0) if sub_before else 0

        updated_sub = await sub_col.find_one_and_update(
            {"user_id": user_id},
            {
                "$inc": {
                    "credits_remaining": amount,
                    "credits_total": amount
                },
                "$set": {"updated_at": now}
            },
            return_document=ReturnDocument.AFTER
        )

        balance_after = updated_sub.get("credits_remaining", balance_before + amount)

        tx = {
            "user_id": user_id,
            "transaction_type": "grant",
            "amount": amount,
            "feature": reason,
            "reference_id": reference_id,
            "balance_before": balance_before,
            "balance_after": balance_after,
            "created_at": now
        }
        await tx_col.insert_one(tx)
        return updated_sub

    @staticmethod
    async def get_credit_summary(db, user_id: str) -> dict:
        """
        Returns credit summary: total granted, total consumed/deducted, and remaining balance.
        """
        sub = await CreditService.get_or_create_subscription(db, user_id)
        remaining = sub.get("credits_remaining", 0)
        total_in_sub = sub.get("credits_total", remaining)

        cursor = db["credit_transactions"].find({"user_id": user_id})
        total_granted = 0
        total_consumed = 0
        async for tx in cursor:
            ttype = tx.get("transaction_type")
            amt = tx.get("amount", 0)
            if ttype == "grant":
                total_granted += amt
            elif ttype == "deduction":
                total_consumed += amt
            elif ttype == "refund":
                total_consumed -= amt

        if total_granted == 0:
            total_granted = total_in_sub

        return {
            "plan_id": sub.get("plan_id", "FREE"),
            "credits_total": max(total_granted, total_in_sub),
            "credits_granted": max(total_granted, total_in_sub),
            "credits_consumed": max(total_consumed, 0),
            "credits_remaining": remaining
        }

    @staticmethod
    async def get_history(db, user_id: str):
        cursor = db["credit_transactions"].find({"user_id": user_id}).sort("created_at", -1)
        history = []
        async for tx in cursor:
            tx["id"] = str(tx.pop("_id"))
            history.append(tx)
        return history
