from fastapi import APIRouter, Depends
from bson import ObjectId

from app.core.security import require_influencer, CurrentUser
from app.core.database import get_database
from app.services.influencer_dashboard_service import (
    InfluencerDashboardService,
    ACTIVE_COLLABORATION_STATUSES,
    COMPLETED_COLLABORATION_STATUSES,
    VERIFIED_PAID_EARNING_STATUSES,
    EXCLUDED_EARNING_STATUSES,
    safe_float,
    to_iso,
)
from app.services.marketplace_agreement_service import MarketplaceAgreementService

router = APIRouter(prefix="/influencer/earnings", tags=["Influencer Earnings"])


@router.get("")
async def get_my_earnings(current_user: CurrentUser = Depends(require_influencer)):
    """Return authoritative verified/paid, escrow, and pending earnings for the authenticated influencer."""
    user_id = str(current_user.id)
    db = get_database()
    profile_doc = await db["influencer_profiles"].find_one({"user_id": user_id})

    stats = await InfluencerDashboardService.compute_statistics(
        user_id=user_id,
        profile_doc=profile_doc,
        db=db,
    )
    wallet_data = await MarketplaceAgreementService.get_wallet_and_earnings(user_id=user_id, db=db)

    earnings = []
    seen_ids = set()
    cand_list = list(stats["candidate_strings"])

    # 1. Verified/tracked records in influencer_earnings
    e_docs = await db["influencer_earnings"].find(
        {"influencer_id": {"$in": cand_list}}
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
                "stage_label": "Settled" if st in VERIFIED_PAID_EARNING_STATUSES else st.replace("_", " ").title(),
                "created_at": to_iso(e.get("created_at")),
            }
        )

    # 1b. Marketplace Wallet Payouts released by Admin
    payout_docs = await db["marketplace_payouts"].find(
        {
            "$or": [
                {"influencer_user_id": {"$in": cand_list}},
                {"influencer_id": {"$in": cand_list}},
            ]
        }
    ).sort("created_at", -1).to_list(length=200)
    for p in payout_docs:
        pid = str(p["_id"])
        ref_id = str(p.get("collaboration_id") or p.get("hiring_request_id") or "")
        if ref_id and ref_id in seen_ids:
            continue
        if ref_id:
            seen_ids.add(ref_id)
        st = str(p.get("status") or p.get("payout_status") or "completed").lower()
        amt = safe_float(p.get("amount") or p.get("net_amount") or p.get("payout_amount"), 0.0)
        earnings.append(
            {
                "id": pid,
                "collaboration_id": ref_id or pid,
                "campaign_name": p.get("campaign_title") or p.get("notes") or "Wallet Payout",
                "business_name": p.get("business_name") or "DhandhaGrow Escrow",
                "amount": amt,
                "status": "paid" if st in VERIFIED_PAID_EARNING_STATUSES else st,
                "stage_label": "Settled to Wallet" if st in VERIFIED_PAID_EARNING_STATUSES else st.replace("_", " ").title(),
                "created_at": to_iso(p.get("created_at")),
            }
        )

    # 2. Collaborations not already represented in influencer_earnings / payouts
    for c in stats["raw_collabs"]:
        cid = str(c["_id"])
        hr_ref = str(c.get("hiring_request_id") or "")
        if cid in seen_ids or (hr_ref and hr_ref in seen_ids):
            continue
        seen_ids.add(cid)
        if hr_ref:
            seen_ids.add(hr_ref)
        st = str(c.get("status") or "").lower()
        pay_st = str(c.get("payment_status") or "").lower()
        if st in COMPLETED_COLLABORATION_STATUSES and pay_st not in EXCLUDED_EARNING_STATUSES:
            display_status = "paid"
            stage_label = "Completed & Settled"
        elif pay_st in VERIFIED_PAID_EARNING_STATUSES:
            display_status = "paid" if st in COMPLETED_COLLABORATION_STATUSES else "escrow"
            stage_label = "Completed & Settled" if st in COMPLETED_COLLABORATION_STATUSES else "Escrow Protected"
        elif st in EXCLUDED_EARNING_STATUSES or pay_st in EXCLUDED_EARNING_STATUSES:
            display_status = pay_st or st or "cancelled"
            stage_label = display_status.replace("_", " ").title()
        else:
            display_status = "pending"
            stage_label = "In Progress" if st in ACTIVE_COLLABORATION_STATUSES else "Pending Payment"

        camp_name = c.get("campaign_name") or c.get("title") or "Brand Collaboration"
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
                "stage_label": stage_label,
                "created_at": to_iso(c.get("created_at")),
            }
        )

    # 2b. Active/Completed hiring requests not yet linked to collaborations
    extra_hrs = await db["hiring_requests"].find(
        {
            "$or": [
                {"influencer_user_id": {"$in": cand_list}},
                {"influencer_id": {"$in": cand_list}},
            ]
        }
    ).sort("updated_at", -1).to_list(length=200)
    for hr in extra_hrs:
        hr_id = str(hr["_id"])
        if hr_id in seen_ids:
            continue
        st = str(hr.get("status") or "").lower()
        pay_st = str(hr.get("payment_status") or "").lower()
        if st not in ACTIVE_COLLABORATION_STATUSES and st not in COMPLETED_COLLABORATION_STATUSES:
            continue
        amt = safe_float(
            hr.get("agreed_budget") or hr.get("proposed_compensation") or hr.get("agreed_amount") or hr.get("budget"),
            0.0,
        )
        if amt <= 0:
            continue
        seen_ids.add(hr_id)
        if st in COMPLETED_COLLABORATION_STATUSES and pay_st not in EXCLUDED_EARNING_STATUSES:
            disp_st = "paid"
            stage_lbl = "Completed & Settled"
        elif pay_st == "paid":
            disp_st = "escrow"
            stage_lbl = "Escrow Deposited"
        else:
            disp_st = "pending"
            stage_lbl = st.replace("_", " ").title()
        earnings.append(
            {
                "id": hr_id,
                "collaboration_id": hr_id,
                "campaign_name": hr.get("campaign_title") or hr.get("campaign_name") or hr.get("title") or "Brand Collaboration",
                "business_name": hr.get("business_name") or hr.get("brand_name") or "Brand Partner",
                "amount": amt,
                "status": disp_st,
                "stage_label": stage_lbl,
                "created_at": to_iso(hr.get("created_at")),
            }
        )

    total_paid = stats["total_earnings"]
    total_pending = sum(
        safe_float(e.get("amount"), 0.0)
        for e in earnings
        if str(e.get("status") or "").lower() in {"pending", "escrow", "processing", "approved"}
    )
    if total_pending == 0.0:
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

    settled_count = sum(1 for e in earnings if str(e.get("status") or "").lower() in VERIFIED_PAID_EARNING_STATUSES)
    pending_count = sum(
        1 for e in earnings if str(e.get("status") or "").lower() in {"pending", "escrow", "processing", "approved"}
    )

    return {
        "success": True,
        "data": {
            "earnings": earnings,
            "collaboration_earnings": earnings,
            "cashfree_transactions": cashfree_transactions,
            "wallet": wallet_data,
            "summary": {
                "total_pending": round(total_pending, 2),
                "total_paid": round(total_paid, 2),
                "total_earned": round(total_paid, 2),
                "escrow_held": round(safe_float(wallet_data.get("pending_escrow"), 0.0), 2),
                "wallet_balance": round(safe_float(wallet_data.get("available_balance"), 0.0), 2),
                "settled_count": settled_count,
                "pending_count": pending_count,
                "completed_collaborations": stats.get("completed_collaborations", 0),
                "currency": "INR",
            },
        },
    }

