from fastapi import APIRouter, Depends
from bson import ObjectId

from app.core.security import require_influencer, CurrentUser
from app.core.database import get_database
from app.services.influencer_dashboard_service import (
    InfluencerDashboardService,
    COMPLETED_COLLABORATION_STATUSES,
    VERIFIED_PAID_EARNING_STATUSES,
    EXCLUDED_EARNING_STATUSES,
    safe_float,
    to_iso,
)

router = APIRouter(prefix="/influencer/earnings", tags=["Influencer Earnings"])


@router.get("")
async def get_my_earnings(current_user: CurrentUser = Depends(require_influencer)):
    """Return authoritative verified/paid and pending earnings for the authenticated influencer."""
    user_id = str(current_user.id)
    db = get_database()
    profile_doc = await db["influencer_profiles"].find_one({"user_id": user_id})

    stats = await InfluencerDashboardService.compute_statistics(
        user_id=user_id,
        profile_doc=profile_doc,
        db=db,
    )

    earnings = []
    seen_ids = set()

    # 1. Verified/tracked records in influencer_earnings
    e_docs = await db["influencer_earnings"].find(
        {"influencer_id": {"$in": list(stats["candidate_strings"])}}
    ).sort("created_at", -1).to_list(length=200)
    for e in e_docs:
        eid = str(e["_id"])
        st = str(e.get("status") or "pending").lower()
        amt = safe_float(e.get("amount") or e.get("net_amount"), 0.0)
        if e.get("collaboration_id"):
            seen_ids.add(str(e["collaboration_id"]))
        earnings.append(
            {
                "id": eid,
                "collaboration_id": str(e.get("collaboration_id") or ""),
                "campaign_name": e.get("campaign_title") or e.get("campaign_name") or "Brand Collaboration",
                "business_name": e.get("business_name") or "Brand Partner",
                "amount": amt,
                "status": st,
                "created_at": to_iso(e.get("created_at")),
            }
        )

    # 2. Collaborations not already represented in influencer_earnings
    for c in stats["raw_collabs"]:
        cid = str(c["_id"])
        if cid in seen_ids:
            continue
        st = str(c.get("status") or "").lower()
        pay_st = str(c.get("payment_status") or "").lower()
        if st in COMPLETED_COLLABORATION_STATUSES and pay_st not in EXCLUDED_EARNING_STATUSES:
            display_status = "paid"
        elif pay_st in VERIFIED_PAID_EARNING_STATUSES:
            display_status = "paid"
        elif st in EXCLUDED_EARNING_STATUSES or pay_st in EXCLUDED_EARNING_STATUSES:
            display_status = pay_st or st or "cancelled"
        else:
            display_status = "pending"

        camp_name = c.get("title") or "Brand Collaboration"
        business_name = c.get("brand_name") or "Brand Partner"

        camp_id = str(c.get("campaign_id") or "")
        if camp_id and ObjectId.is_valid(camp_id):
            camp = await db["campaigns"].find_one({"_id": ObjectId(camp_id)})
            if camp:
                camp_name = camp.get("name") or camp.get("title") or camp_name
                biz_id = str(camp.get("business_id") or c.get("business_id") or "")
                if biz_id and ObjectId.is_valid(biz_id):
                    biz = await db["businesses"].find_one({"_id": ObjectId(biz_id)})
                    if biz:
                        business_name = biz.get("business_name") or biz.get("name") or business_name

        amt = safe_float(c.get("payout_amount") or c.get("agreed_price") or c.get("amount"), 0.0)
        earnings.append(
            {
                "id": cid,
                "collaboration_id": cid,
                "campaign_name": camp_name,
                "business_name": business_name,
                "amount": amt,
                "status": display_status,
                "created_at": to_iso(c.get("created_at")),
            }
        )

    total_paid = stats["total_earnings"]
    total_pending = stats["pending_payouts"]

    # 3. Cashfree payment transaction history for this influencer
    cf_docs = await db["payment_transactions"].find(
        {"user_id": user_id}
    ).sort("created_at", -1).to_list(length=100)
    cashfree_transactions = []
    for tx in cf_docs:
        tx_id = str(tx.get("transaction_id") or tx.get("_id"))
        cashfree_transactions.append(
            {
                "id": str(tx["_id"]),
                "transaction_id": tx_id,
                "order_id": tx.get("order_id") or "",
                "plan_id": tx.get("plan_id") or "",
                "plan_name": tx.get("plan_name") or tx.get("plan_id") or "Payment",
                "amount": safe_float(tx.get("amount") or tx.get("total_payable"), 0.0),
                "currency": tx.get("currency") or "INR",
                "status": str(tx.get("status") or "pending").lower(),
                "payment_mode": tx.get("payment_mode") or "Cashfree",
                "provider_reference": tx.get("provider_reference") or "",
                "receipt_url": f"/api/v1/payments/transactions/{tx_id}/receipt",
                "created_at": to_iso(tx.get("created_at")),
            }
        )

    return {
        "success": True,
        "data": {
            "earnings": earnings,
            "collaboration_earnings": earnings,
            "cashfree_transactions": cashfree_transactions,
            "summary": {
                "total_pending": total_pending,
                "total_paid": total_paid,
                "total_earned": total_paid,
                "completed_collaborations": stats.get("completed_collaborations", 0),
                "currency": "INR",
            },
        },
    }

