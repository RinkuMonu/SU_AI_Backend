"""Idempotent backfill & relationship repair service for Business-Influencer Marketplace.

Safely maps existing registered Businesses, Brand Kits, Influencer Profiles,
and Hiring Requests to canonical user_id / profile_id / business_id references
without deleting records, duplicating accounts, or overwriting populated data.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from bson import ObjectId

from app.core.database import get_database
from app.services.influencer_dashboard_service import utc_now

logger = logging.getLogger(__name__)

PLACEHOLDER_NAMES = {"", "my business", "test business", "test brand", "untitled", "untitled business"}


class MarketplaceBackfillService:
    """Safe, idempotent relationship repair utility for existing MongoDB records."""

    @classmethod
    async def run_backfill(cls, db: Any = None, dry_run: bool = False) -> Dict[str, Any]:
        database = db if db is not None else get_database()
        report: Dict[str, Any] = {
            "dry_run": dry_run,
            "businesses_mapped": 0,
            "businesses_created_for_onboarded_owners": 0,
            "brand_kits_linked": 0,
            "influencer_profiles_repaired": 0,
            "influencer_profiles_created_for_onboarded": 0,
            "hiring_requests_repaired": 0,
            "unmappable_records": {
                "businesses_without_owner_or_data": [],
                "orphan_influencer_profiles": [],
                "orphan_hiring_requests": [],
            },
        }

        await cls._backfill_businesses_and_kits(database, report, dry_run)
        await cls._backfill_influencers(database, report, dry_run)
        await cls._backfill_hiring_requests(database, report, dry_run)
        return report

    @classmethod
    async def _backfill_businesses_and_kits(
        cls,
        database: Any,
        report: Dict[str, Any],
        dry_run: bool,
    ) -> None:
        now = utc_now()
        biz_docs = await database["businesses"].find({}).to_list(length=1000)
        kits = await database["brand_kits"].find({}).to_list(length=3000)

        kits_by_biz_id: Dict[str, Dict[str, Any]] = {}
        kits_by_owner: Dict[str, Dict[str, Any]] = {}
        for k in kits:
            bid = str(k.get("business_id") or "")
            oid = str(k.get("owner_id") or k.get("user_id") or "")
            if bid:
                kits_by_biz_id.setdefault(bid, k)
            if oid:
                if oid not in kits_by_owner or (k.get("brand_kit_completed") and not kits_by_owner[oid].get("brand_kit_completed")):
                    kits_by_owner[oid] = k

        biz_by_owner: Dict[str, Dict[str, Any]] = {}
        for b in biz_docs:
            bid = str(b["_id"])
            raw_owner = str(b.get("owner_id") or b.get("ownerId") or b.get("user_id") or b.get("userId") or "")
            if raw_owner:
                biz_by_owner[raw_owner] = b

            owner_user = (
                await database["users"].find_one({"_id": ObjectId(raw_owner)})
                if raw_owner and ObjectId.is_valid(raw_owner)
                else None
            )
            kit = kits_by_biz_id.get(bid) or (kits_by_owner.get(raw_owner) if raw_owner else None)

            if not owner_user and not (kit and kit.get("brand_kit_completed")):
                b_name = str(b.get("name") or b.get("business_name") or "").strip()
                if b_name.lower() in PLACEHOLDER_NAMES and not b.get("brand_kit_completed"):
                    report["unmappable_records"]["businesses_without_owner_or_data"].append(
                        {"business_id": bid, "reason": "missing_owner_and_incomplete"}
                    )
                continue

            biz_updates: Dict[str, Any] = {}
            if raw_owner and not b.get("owner_id"):
                biz_updates["owner_id"] = raw_owner
            if raw_owner and not b.get("ownerId"):
                biz_updates["ownerId"] = raw_owner

            # Fill missing business_name / category / logo / description from existing name or brand_kit ONLY if empty/placeholder
            existing_name = str(b.get("name") or "").strip()
            existing_bname = str(b.get("business_name") or "").strip()
            kit_name = str(kit.get("business_name") or "").strip() if kit else ""
            real_name = (
                existing_name if existing_name.lower() not in PLACEHOLDER_NAMES
                else (existing_bname if existing_bname.lower() not in PLACEHOLDER_NAMES else kit_name)
            )
            if real_name:
                if existing_bname.lower() in PLACEHOLDER_NAMES:
                    biz_updates["business_name"] = real_name
                if existing_name.lower() in PLACEHOLDER_NAMES:
                    biz_updates["name"] = real_name

            if kit:
                if not b.get("category") and kit.get("business_category"):
                    biz_updates["category"] = kit["business_category"]
                if not b.get("description") and kit.get("business_description"):
                    biz_updates["description"] = kit["business_description"]
                if not b.get("logo_url") and kit.get("logo_url"):
                    biz_updates["logo_url"] = kit["logo_url"]
                if kit.get("brand_kit_completed") and not b.get("brand_kit_completed"):
                    biz_updates["brand_kit_completed"] = True
                    biz_updates["brand_kit_status"] = "completed"

                # Link brand_kit.business_id back to businesses._id if missing
                if str(kit.get("business_id") or "") != bid and not kit.get("business_id"):
                    report["brand_kits_linked"] += 1
                    if not dry_run:
                        await database["brand_kits"].update_one(
                            {"_id": kit["_id"]},
                            {"$set": {"business_id": bid, "updated_at": now}},
                        )

            if biz_updates:
                biz_updates["updated_at"] = now
                report["businesses_mapped"] += 1
                if not dry_run:
                    await database["businesses"].update_one({"_id": b["_id"]}, {"$set": biz_updates})

        # Ensure completed business owners without a businesses document get one safely
        biz_users = await database["users"].find(
            {"role": {"$in": ["businessman", "business", "merchant", "brand"]}}
        ).to_list(length=500)
        for u in biz_users:
            uid = str(u["_id"])
            if uid in biz_by_owner:
                continue
            kit = kits_by_owner.get(uid)
            has_completion = bool(
                u.get("onboardingCompleted")
                or str(u.get("onboarding_status") or "").lower() == "completed"
                or (kit and kit.get("brand_kit_completed"))
            )
            biz_name = (
                (kit.get("business_name") if kit else None)
                or u.get("businessName")
                or u.get("business_name")
                or ""
            ).strip()
            if has_completion and biz_name and biz_name.lower() not in PLACEHOLDER_NAMES:
                report["businesses_created_for_onboarded_owners"] += 1
                if not dry_run:
                    new_biz = {
                        "owner_id": uid,
                        "ownerId": uid,
                        "user_id": uid,
                        "name": biz_name,
                        "business_name": biz_name,
                        "category": (kit.get("business_category") if kit else None) or "General",
                        "description": (kit.get("business_description") if kit else None) or "",
                        "logo_url": kit.get("logo_url") if kit else None,
                        "location": (kit.get("city") if kit else None) or "India",
                        "brand_kit_completed": bool(kit and kit.get("brand_kit_completed")),
                        "onboarding_completed": True,
                        "is_verified": False,
                        "created_at": now,
                        "updated_at": now,
                    }
                    res = await database["businesses"].insert_one(new_biz)
                    if kit and not kit.get("business_id"):
                        await database["brand_kits"].update_one(
                            {"_id": kit["_id"]},
                            {"$set": {"business_id": str(res.inserted_id), "updated_at": now}},
                        )

    @classmethod
    async def _backfill_influencers(
        cls,
        database: Any,
        report: Dict[str, Any],
        dry_run: bool,
    ) -> None:
        now = utc_now()
        inf_users = await database["users"].find(
            {"role": {"$in": ["influencer", "creator", "Influencer", "Creator"]}}
        ).to_list(length=500)

        seen_uids = set()
        for u in inf_users:
            uid = str(u["_id"])
            seen_uids.add(uid)
            prof = await database["influencer_profiles"].find_one({"$or": [{"user_id": uid}, {"user_id": u["_id"]}]})
            if not prof:
                # Only auto-create profile for completed onboarding accounts that lack one
                if u.get("onboardingCompleted") or str(u.get("onboarding_status") or "").lower() == "completed":
                    report["influencer_profiles_created_for_onboarded"] += 1
                    if not dry_run:
                        await database["influencer_profiles"].insert_one(
                            {
                                "user_id": uid,
                                "full_name": u.get("fullName") or u.get("name") or "",
                                "username": (u.get("username") or "").lstrip("@"),
                                "profile_image": u.get("profileImageUrl") or u.get("image") or "",
                                "niches": [],
                                "onboarding_status": "COMPLETED",
                                "verification_status": "UNVERIFIED",
                                "created_at": now,
                                "updated_at": now,
                            }
                        )
                continue

            p_updates: Dict[str, Any] = {}
            if not isinstance(prof.get("user_id"), str):
                p_updates["user_id"] = uid
            if not (prof.get("username") or "").strip() and u.get("username"):
                p_updates["username"] = str(u["username"]).lstrip("@").strip()
            if not (prof.get("full_name") or prof.get("fullName") or "").strip() and (u.get("fullName") or u.get("name")):
                p_updates["full_name"] = (u.get("fullName") or u.get("name")).strip()
                p_updates["fullName"] = p_updates["full_name"]
            if not prof.get("niches") and prof.get("category"):
                p_updates["niches"] = [str(prof["category"]).strip()]
                if not prof.get("primary_niche"):
                    p_updates["primary_niche"] = str(prof["category"]).strip()
            if not prof.get("verification_status"):
                p_updates["verification_status"] = "UNVERIFIED"

            if p_updates:
                p_updates["updated_at"] = now
                report["influencer_profiles_repaired"] += 1
                if not dry_run:
                    await database["influencer_profiles"].update_one({"_id": prof["_id"]}, {"$set": p_updates})

        # Flag orphan influencer_profiles whose user_id has no record in users
        all_profs = await database["influencer_profiles"].find({}).to_list(length=500)
        for p in all_profs:
            p_uid = str(p.get("user_id") or "")
            if p_uid in seen_uids:
                continue
            u_exists = await database["users"].find_one({"_id": ObjectId(p_uid)}, {"_id": 1}) if ObjectId.is_valid(p_uid) else None
            if not u_exists:
                report["unmappable_records"]["orphan_influencer_profiles"].append(
                    {
                        "profile_id": str(p["_id"]),
                        "user_id": p_uid,
                        "username": p.get("username"),
                        "reason": "linked_user_not_found",
                    }
                )

    @classmethod
    async def _backfill_hiring_requests(
        cls,
        database: Any,
        report: Dict[str, Any],
        dry_run: bool,
    ) -> None:
        now = utc_now()
        hrs = await database["hiring_requests"].find({}).to_list(length=500)
        for hr in hrs:
            hr_id = str(hr["_id"])
            bid = str(hr.get("business_id") or "")
            hid = str(hr.get("hirer_id") or hr.get("business_user_id") or "")
            updates: Dict[str, Any] = {}

            biz_doc = await database["businesses"].find_one({"_id": ObjectId(bid)}) if ObjectId.is_valid(bid) else None
            if not biz_doc and (hid or bid):
                owner_key = hid or bid
                biz_doc = await database["businesses"].find_one(
                    {"$or": [{"owner_id": owner_key}, {"ownerId": owner_key}, {"user_id": owner_key}]}
                )
                if not biz_doc:
                    kit = await database["brand_kits"].find_one({"owner_id": owner_key})
                    if kit:
                        k_bid = str(kit.get("business_id") or "")
                        if ObjectId.is_valid(k_bid):
                            biz_doc = await database["businesses"].find_one({"_id": ObjectId(k_bid)})
                        if not biz_doc and kit.get("business_name"):
                            if not hr.get("business_name"):
                                updates["business_name"] = kit["business_name"]
                            if k_bid:
                                updates["business_profile_id"] = k_bid

            if biz_doc:
                resolved_bid = str(biz_doc["_id"])
                resolved_owner = str(biz_doc.get("owner_id") or biz_doc.get("ownerId") or hid or "")
                if bid != resolved_bid:
                    updates["business_id"] = resolved_bid
                if not hr.get("business_profile_id"):
                    updates["business_profile_id"] = resolved_bid
                if resolved_owner and not hr.get("business_user_id"):
                    updates["business_user_id"] = resolved_owner
                if not hr.get("business_name"):
                    updates["business_name"] = biz_doc.get("business_name") or biz_doc.get("name") or "Brand Partner"
            else:
                if hid and not hr.get("business_user_id"):
                    updates["business_user_id"] = hid
                u_exists = await database["users"].find_one({"_id": ObjectId(hid)}, {"_id": 1}) if ObjectId.is_valid(hid) else None
                if not u_exists:
                    report["unmappable_records"]["orphan_hiring_requests"].append(
                        {
                            "hiring_request_id": hr_id,
                            "business_id": bid,
                            "hirer_id": hid,
                            "stored_business_name": hr.get("business_name"),
                            "reason": "sender_user_and_business_missing",
                        }
                    )

            # Influencer user/profile ID mapping
            inf_uid = str(hr.get("influencer_user_id") or "")
            inf_pid = str(hr.get("influencer_id") or "")
            inf_prof = None
            if inf_uid:
                inf_prof = await database["influencer_profiles"].find_one({"user_id": inf_uid})
            if not inf_prof and ObjectId.is_valid(inf_pid):
                inf_prof = await database["influencer_profiles"].find_one({"_id": ObjectId(inf_pid)})
            if inf_prof:
                if not hr.get("influencer_user_id") and inf_prof.get("user_id"):
                    updates["influencer_user_id"] = str(inf_prof["user_id"])
                if not hr.get("influencer_profile_id"):
                    updates["influencer_profile_id"] = str(inf_prof["_id"])

            if updates:
                updates["updated_at"] = now
                report["hiring_requests_repaired"] += 1
                if not dry_run:
                    await database["hiring_requests"].update_one({"_id": hr["_id"]}, {"$set": updates})

