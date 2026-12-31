"""Business-Influencer Marketplace Connection API endpoints."""

import asyncio
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.core.security import CurrentUser, create_access_token, decode_access_token, get_current_user, require_admin, require_businessman, require_influencer
from app.services.notification_stream import notification_stream
from app.schemas.marketplace import (
    BusinessRespondPayload,
    CollaborationRequestCreate,
    InfluencerRespondPayload,
    InfluencerToBusinessRequestCreate,
    MarketplaceChatMessageCreate,
    StatusTransitionPayload,
)
from app.services.influencer_dashboard_service import (
    InfluencerDashboardService,
    STANDARD_BUSINESS_CATEGORIES,
    sanitize_string_list,
)
from app.services.marketplace_service import MarketplaceService
from app.services.marketplace_agreement_service import (
    MarketplaceAgreementService,
    PLATFORM_FEE_TAX_INR,
    PLATFORM_SERVICE_FEE_INR,
    PLATFORM_TOTAL_FEE_INR,
)
from app.core.database import get_database

router = APIRouter(tags=["Marketplace Connection"])
notifications_router = APIRouter(tags=["User Notifications"])


class SignAgreementPayload(BaseModel):
    signer_name: str
    declaration_accepted: bool = True
    signer_title: Optional[str] = None
    signature_image: Optional[str] = None


class DeclineAgreementPayload(BaseModel):
    reason: str


class PaymentVerifyPayload(BaseModel):
    order_id: str
    payment_id: Optional[str] = None
    signature: Optional[str] = None


class AdminReviewAgreementPayload(BaseModel):
    action: str
    notes: Optional[str] = None


class AdminResolveDisputePayload(BaseModel):
    action: str
    resolution_notes: str


# =====================================================================
# 1. DYNAMIC DISCOVERY (BUSINESS <-> INFLUENCER)
# =====================================================================

@router.get("/categories")
async def get_marketplace_categories():
    return {"success": True, "data": STANDARD_BUSINESS_CATEGORIES}


@router.get("/service-fee")
async def get_marketplace_service_fee():
    return {
        "success": True,
        "data": {
            "service_fee": PLATFORM_SERVICE_FEE_INR,
            "currency": "INR",
            "tax_percentage": 18,
            "tax_amount": PLATFORM_FEE_TAX_INR,
            "total_fee": PLATFORM_TOTAL_FEE_INR,
            "fee_description": "Platform Escrow & Contract Protection Fee (₹200 base + 18% GST)",
        },
    }


@router.get("/agreements")
async def list_my_marketplace_agreements(
    status_filter: Optional[str] = Query(None, alias="status"),
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    items = await MarketplaceAgreementService.list_my_agreements(
        user_id=str(current_user.id),
        user_role=role,
        status_filter=status_filter,
    )
    return {"success": True, "data": items, "agreements": items}


@router.get("/agreements/{agreement_number}/pdf")
async def download_agreement_pdf_by_number(
    agreement_number: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    db = get_database()
    ag = await db["marketplace_agreements"].find_one({"agreement_number": agreement_number})
    if not ag:
        raise HTTPException(status_code=404, detail="Agreement not found")
    role = str(getattr(current_user, "role", "") or "").lower()
    await MarketplaceAgreementService.authorize_request_participant(
        str(ag.get("hiring_request_id") or ""),
        str(current_user.id),
        role,
        db,
    )
    pdf_bytes = MarketplaceAgreementService.render_agreement_pdf(ag)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="Agreement_{agreement_number}.pdf"'},
    )


@router.get("/earnings")
async def get_creator_marketplace_earnings(
    current_user: CurrentUser = Depends(get_current_user),
):
    data = await MarketplaceAgreementService.get_wallet_and_earnings(str(current_user.id))
    return {"success": True, "data": data}


@router.get("/wallet")
async def get_creator_marketplace_wallet(
    current_user: CurrentUser = Depends(get_current_user),
):
    data = await MarketplaceAgreementService.get_wallet_and_earnings(str(current_user.id))
    return {"success": True, "data": data}


# =====================================================================
# ADMIN MARKETPLACE OVERSIGHT & AGREEMENT APPROVALS
# =====================================================================

@router.get("/admin/overview")
async def get_admin_marketplace_overview(
    current_user: CurrentUser = Depends(require_admin),
):
    data = await MarketplaceAgreementService.get_admin_overview()
    return {"success": True, "data": data}


@router.get("/admin/hiring-requests")
async def get_admin_hiring_requests(
    status_filter: Optional[str] = Query(None, alias="status"),
    current_user: CurrentUser = Depends(require_admin),
):
    items = await MarketplaceAgreementService.list_admin_hiring_requests(status_filter=status_filter)
    return {"success": True, "data": items}


@router.post("/admin/hiring-requests/{request_id}/review-agreement")
async def admin_review_marketplace_agreement(
    request_id: str,
    payload: AdminReviewAgreementPayload,
    current_user: CurrentUser = Depends(require_admin),
):
    return await MarketplaceAgreementService.admin_review_agreement(
        request_id=request_id,
        action=payload.action,
        notes=payload.notes,
        admin_user_id=str(current_user.id),
    )


@router.post("/admin/hiring-requests/{request_id}/resolve-dispute")
async def admin_resolve_marketplace_dispute(
    request_id: str,
    payload: AdminResolveDisputePayload,
    current_user: CurrentUser = Depends(require_admin),
):
    return await MarketplaceAgreementService.admin_resolve_dispute(
        request_id=request_id,
        action=payload.action,
        resolution_notes=payload.resolution_notes,
        admin_user_id=str(current_user.id),
    )


@router.post("/admin/hiring-requests/{request_id}/release-payout-to-wallet")
async def admin_release_marketplace_payout(
    request_id: str,
    notes: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(require_admin),
):
    return await MarketplaceAgreementService.admin_release_payout_to_wallet(
        request_id=request_id,
        notes=notes,
        admin_user_id=str(current_user.id),
    )


@router.get("/discover")
async def discover_influencers_for_business(
    search: Optional[str] = Query(None, description="Search by influencer name, username, or bio"),
    niche: Optional[str] = Query(None, description="Filter by niche/category"),
    category: Optional[str] = Query(None, description="Alias for niche filter"),
    location: Optional[str] = Query(None, description="Filter by location"),
    verification_status: Optional[str] = Query(None, description="VERIFIED, PENDING, or UNVERIFIED"),
    is_verified: Optional[bool] = Query(None, description="Filter strictly verified influencers"),
    platform: Optional[str] = Query(None, description="instagram, youtube, facebook, linkedin"),
    min_followers: Optional[int] = Query(None, ge=0),
    max_followers: Optional[int] = Query(None, ge=0),
    min_engagement: Optional[float] = Query(None, ge=0, le=100),
    sort_by: Optional[str] = Query("completion", description="completion, followers, engagement, verified, recent"),
    page: int = Query(1, ge=1),
    limit: int = Query(12, ge=1, le=50),
    current_user: CurrentUser = Depends(require_businessman),
):
    result = await MarketplaceService.discover_influencers(
        business_user_id=str(current_user.id),
        search=search,
        niche=niche or category,
        location=location,
        verification_status=verification_status,
        is_verified=is_verified,
        platform=platform,
        min_followers=min_followers,
        max_followers=max_followers,
        min_engagement=min_engagement,
        sort_by=sort_by,
        page=page,
        limit=limit,
    )
    return {"success": True, "data": result}


@router.get("/influencers/{influencer_id}/verification-status")
async def get_influencer_verification_status(
    influencer_id: str,
    current_user: CurrentUser = Depends(require_businessman),
):
    status_info = await MarketplaceService.get_influencer_verification_status(
        business_user_id=str(current_user.id),
        influencer_id=influencer_id,
    )
    return {"success": True, "data": status_info}


@router.get("/influencers/{influencer_id}")
async def get_discoverable_influencer_detail(
    influencer_id: str,
    current_user: CurrentUser = Depends(require_businessman),
):
    card = await MarketplaceService.get_public_influencer_detail(
        business_user_id=str(current_user.id),
        influencer_id=influencer_id,
    )
    return {"success": True, "data": card}


@router.get("/businesses")
async def discover_businesses_for_influencer(
    category: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    location: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(12, ge=1, le=50),
    current_user: CurrentUser = Depends(require_influencer),
):
    user_id = str(current_user.id)
    db = get_database()
    profile_doc = await db["influencer_profiles"].find_one({"user_id": user_id}) or {}
    niches = sanitize_string_list(profile_doc.get("niches"), max_items=10)
    if not niches and profile_doc.get("primary_niche"):
        niches = [str(profile_doc["primary_niche"])]

    res = await InfluencerDashboardService.list_recommended_businesses(
        user_id=user_id,
        category=category,
        search=search,
        location=location,
        page=page,
        limit=limit,
        creator_niches=niches,
        db=db,
    )
    return {"success": True, **res, "data": res}


@router.get("/businesses/{business_id}")
async def get_discoverable_business_detail(
    business_id: str,
    current_user: CurrentUser = Depends(require_influencer),
):
    card = await MarketplaceService.get_public_business_detail(
        influencer_user_id=str(current_user.id),
        business_id=business_id,
    )
    return {"success": True, "data": card}


# =====================================================================
# 2. SHARED COLLABORATION REQUESTS & STATUS LIFECYCLE
# =====================================================================

@router.post("/hiring", status_code=status.HTTP_201_CREATED)
async def create_collaboration_request(
    payload: CollaborationRequestCreate,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    data = payload.model_dump()
    if role in {"influencer", "creator"}:
        created = await MarketplaceService.create_influencer_to_business_request(
            influencer_user_id=str(current_user.id),
            payload_data=data,
        )
    elif role in {"businessman", "business", "merchant", "brand", "admin"}:
        created = await MarketplaceService.create_collaboration_request(
            business_user_id=str(current_user.id),
            payload_data=data,
        )
    else:
        raise HTTPException(status_code=403, detail="Business or Influencer role required to send collaboration requests.")
    return {
        "success": True,
        "message": "Collaboration request sent successfully",
        "data": created,
    }


@router.post("/hiring/to-business", status_code=status.HTTP_201_CREATED)
async def create_influencer_to_business_collaboration_request(
    payload: InfluencerToBusinessRequestCreate,
    current_user: CurrentUser = Depends(require_influencer),
):
    created = await MarketplaceService.create_influencer_to_business_request(
        influencer_user_id=str(current_user.id),
        payload_data=payload.model_dump(),
    )
    return {
        "success": True,
        "message": "Collaboration request sent to business successfully",
        "data": created,
    }


@router.post("/hiring/to-influencer", status_code=status.HTTP_201_CREATED)
async def create_business_to_influencer_collaboration_request(
    payload: CollaborationRequestCreate,
    current_user: CurrentUser = Depends(require_businessman),
):
    created = await MarketplaceService.create_collaboration_request(
        business_user_id=str(current_user.id),
        payload_data=payload.model_dump(),
    )
    return {
        "success": True,
        "message": "Collaboration request sent to influencer successfully",
        "data": created,
    }


@router.get("/hiring/incoming")
async def list_incoming_collaboration_requests(
    status_filter: Optional[str] = Query(None, alias="status"),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=50),
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    if role not in {"businessman", "business", "merchant", "brand", "influencer", "creator", "admin", "system_admin", "super_admin"}:
        raise HTTPException(status_code=403, detail="Role selection required to view collaborations.")
    res = await MarketplaceService.list_collaboration_requests(
        user_id=str(current_user.id),
        user_role=role,
        status_filter=status_filter,
        search=search,
        box="incoming",
        page=page,
        limit=limit,
    )
    return {"success": True, "data": res["items"], "items": res["items"], "pagination": res["pagination"]}


@router.get("/hiring/sent")
async def list_sent_collaboration_requests(
    status_filter: Optional[str] = Query(None, alias="status"),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=50),
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    if role not in {"businessman", "business", "merchant", "brand", "influencer", "creator", "admin", "system_admin", "super_admin"}:
        raise HTTPException(status_code=403, detail="Role selection required to view collaborations.")
    res = await MarketplaceService.list_collaboration_requests(
        user_id=str(current_user.id),
        user_role=role,
        status_filter=status_filter,
        search=search,
        box="sent",
        page=page,
        limit=limit,
    )
    return {"success": True, "data": res["items"], "items": res["items"], "pagination": res["pagination"]}


@router.get("/hiring")
async def list_my_collaborations_and_requests(
    status_filter: Optional[str] = Query(None, alias="status"),
    search: Optional[str] = Query(None),
    box: Optional[str] = Query(None, description="incoming, sent, or all"),
    direction: Optional[str] = Query(None, description="BUSINESS_TO_INFLUENCER or INFLUENCER_TO_BUSINESS"),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=50),
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    if role not in {"businessman", "business", "merchant", "brand", "influencer", "creator", "admin", "system_admin", "super_admin"}:
        raise HTTPException(status_code=403, detail="Role selection required to view collaborations.")
    res = await MarketplaceService.list_collaboration_requests(
        user_id=str(current_user.id),
        user_role=role,
        status_filter=status_filter,
        search=search,
        box=box,
        direction_filter=direction,
        page=page,
        limit=limit,
    )
    return {"success": True, "data": res["items"], "items": res["items"], "pagination": res["pagination"]}


@router.get("/hiring/{request_id}")
async def get_collaboration_request_detail(
    request_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    detail = await MarketplaceService.get_collaboration_request_detail(
        request_id=request_id,
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, "data": detail}


@router.put("/hiring/{request_id}/respond")
@router.post("/hiring/{request_id}/respond")
async def influencer_respond_to_request(
    request_id: str,
    payload: InfluencerRespondPayload,
    current_user: CurrentUser = Depends(require_influencer),
):
    updated = await MarketplaceService.respond_as_influencer(
        request_id=request_id,
        user_id=str(current_user.id),
        payload_data=payload.model_dump(),
    )
    return {
        "success": True,
        "message": f"Collaboration request updated to {updated['status']}",
        "data": updated,
        "hiring_request": updated,
    }


@router.put("/hiring/{request_id}/business-respond")
@router.post("/hiring/{request_id}/business-respond")
async def business_respond_to_request(
    request_id: str,
    payload: BusinessRespondPayload,
    current_user: CurrentUser = Depends(require_businessman),
):
    updated = await MarketplaceService.respond_as_business(
        request_id=request_id,
        user_id=str(current_user.id),
        payload_data=payload.model_dump(),
    )
    return {
        "success": True,
        "message": f"Collaboration request updated to {updated['status']}",
        "data": updated,
        "hiring_request": updated,
    }


@router.patch("/collaborations/{request_id}/status")
@router.put("/collaborations/{request_id}/status")
async def update_collaboration_request_status(
    request_id: str,
    payload: StatusTransitionPayload,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    updated = await MarketplaceService.transition_status(
        request_id=request_id,
        actor_user_id=str(current_user.id),
        actor_role=role,
        target_status=payload.status,
        proposed_budget=payload.proposed_budget,
        proposed_terms=payload.proposed_terms,
        proposed_deliverables=payload.proposed_deliverables,
        proposed_timeline=payload.proposed_timeline,
        note=payload.note,
    )
    return {
        "success": True,
        "message": f"Collaboration status updated to {updated['status']}",
        "data": updated,
    }


@router.post("/collaborations/{collab_id}/reviews", status_code=status.HTTP_201_CREATED)
async def create_collaboration_review(
    collab_id: str,
    payload: dict,
    current_user: CurrentUser = Depends(require_businessman),
):
    created = await MarketplaceService.create_influencer_review(
        business_user_id=str(current_user.id),
        collab_id=collab_id,
        rating=int(payload.get("rating") or 0),
        review_text=payload.get("review_text") or payload.get("comment") or "",
    )
    return {"success": True, "message": "Review submitted successfully", "data": created}


@router.get("/influencers/{influencer_id}/reviews")
async def get_public_influencer_reviews(
    influencer_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    res = await MarketplaceService.list_influencer_reviews(influencer_id)
    return {"success": True, "data": res}


# =====================================================================
# 2B. BILATERAL AGREEMENTS, E-SIGNATURES, PDF EXPORT & ESCROW PAYMENTS
# =====================================================================

@router.post("/hiring/{request_id}/make-agreement")
@router.post("/collaborations/{request_id}/make-agreement")
async def make_marketplace_agreement(
    request_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    return await MarketplaceAgreementService.make_agreement(
        request_id=request_id,
        user_id=str(current_user.id),
        user_role=role,
    )


@router.get("/hiring/{request_id}/agreement")
@router.get("/collaborations/{request_id}/agreement")
async def get_marketplace_agreement(
    request_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    return await MarketplaceAgreementService.get_agreement(
        request_id=request_id,
        user_id=str(current_user.id),
        user_role=role,
    )


@router.post("/hiring/{request_id}/sign-agreement")
@router.post("/collaborations/{request_id}/sign-agreement")
async def sign_marketplace_agreement(
    request_id: str,
    payload: SignAgreementPayload,
    raw_req: Request,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    client_ip = raw_req.client.host if raw_req.client else "127.0.0.1"
    return await MarketplaceAgreementService.sign_agreement(
        request_id=request_id,
        signer_name=payload.signer_name,
        declaration_accepted=payload.declaration_accepted,
        signer_title=payload.signer_title,
        signature_image=payload.signature_image,
        ip_address=client_ip,
        user_id=str(current_user.id),
        user_role=role,
    )


@router.post("/hiring/{request_id}/decline-agreement")
@router.post("/collaborations/{request_id}/decline-agreement")
async def decline_marketplace_agreement(
    request_id: str,
    payload: DeclineAgreementPayload,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    return await MarketplaceAgreementService.decline_agreement(
        request_id=request_id,
        reason=payload.reason,
        user_id=str(current_user.id),
        user_role=role,
    )


@router.get("/hiring/{request_id}/agreement/audit")
@router.get("/collaborations/{request_id}/agreement/audit")
async def get_marketplace_agreement_audit(
    request_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    audit = await MarketplaceAgreementService.get_agreement_audit(
        request_id=request_id,
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, "data": audit}


@router.get("/hiring/{request_id}/agreement/pdf")
@router.get("/collaborations/{request_id}/agreement/pdf")
async def download_marketplace_agreement_pdf(
    request_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    _, ag, _ = await MarketplaceAgreementService.ensure_agreement_for_request(
        request_id=request_id,
        user_id=str(current_user.id),
        user_role=role,
    )
    pdf_bytes = MarketplaceAgreementService.render_agreement_pdf(ag)
    agr_num = ag.get("agreement_number") or request_id
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="Agreement_{agr_num}.pdf"'},
    )


@router.post("/hiring/{request_id}/pay-hire-fee")
async def pay_marketplace_hire_fee(
    request_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    order = await MarketplaceAgreementService.initiate_payment_order(
        request_id=request_id,
        payment_type="hire_influencer_fee",
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, **order, "message": "Hiring fee order created."}


@router.post("/hiring/{request_id}/verify-hire-fee")
async def verify_marketplace_hire_fee(
    request_id: str,
    payload: PaymentVerifyPayload,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    return await MarketplaceAgreementService.verify_payment_order(
        request_id=request_id,
        order_id=payload.order_id,
        payment_id=payload.payment_id,
        payment_type="hire_influencer_fee",
        user_id=str(current_user.id),
        user_role=role,
    )


@router.post("/hiring/{request_id}/payment/create")
async def create_marketplace_escrow_payment(
    request_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    order = await MarketplaceAgreementService.initiate_payment_order(
        request_id=request_id,
        payment_type="escrow_deposit",
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, "data": order}


@router.post("/hiring/{request_id}/payment/verify")
async def verify_marketplace_escrow_payment(
    request_id: str,
    payload: PaymentVerifyPayload,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    return await MarketplaceAgreementService.verify_payment_order(
        request_id=request_id,
        order_id=payload.order_id,
        payment_id=payload.payment_id,
        payment_type="escrow_deposit",
        user_id=str(current_user.id),
        user_role=role,
    )


# =====================================================================
# 3. COLLABORATION CHAT ACCESS (UNLOCKED AFTER ACCEPTANCE)
# =====================================================================

@router.get("/hiring/{request_id}/chat")
async def get_collaboration_chat(
    request_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    conv = await MarketplaceService.get_collaboration_chat_room(
        request_id=request_id,
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, "data": conv}


@router.get("/hiring/{request_id}/messages")
async def list_collaboration_chat_messages(
    request_id: str,
    limit: int = Query(50, ge=1, le=100),
    before_id: Optional[str] = Query(None),
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    msgs = await MarketplaceService.list_collaboration_messages(
        request_id=request_id,
        user_id=str(current_user.id),
        user_role=role,
        limit=limit,
        before_id=before_id,
    )
    return {"success": True, "data": msgs}


@router.post("/hiring/{request_id}/messages")
async def send_collaboration_chat_message(
    request_id: str,
    payload: MarketplaceChatMessageCreate,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    msg = await MarketplaceService.send_collaboration_message(
        request_id=request_id,
        user_id=str(current_user.id),
        user_role=role,
        message=payload.message,
        attachments=payload.attachments,
    )
    return {"success": True, "data": msg}


@router.get("/counts")
async def get_marketplace_counts(
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    counts = await MarketplaceService.get_marketplace_counts(str(current_user.id), role)
    return {"success": True, "data": counts, **counts}


@router.get("/refresh")
@router.post("/refresh")
async def refresh_marketplace_snapshot(
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    snap = await MarketplaceService.get_refresh_snapshot(str(current_user.id), role)
    return {"success": True, "data": snap}


# =====================================================================
# 4. SHARED USER NOTIFICATIONS (BUSINESS & INFLUENCER)
# =====================================================================

@notifications_router.get("")
async def list_my_notifications(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=50),
    unread_only: bool = Query(False),
    current_user: CurrentUser = Depends(get_current_user),
):
    res = await InfluencerDashboardService.list_notifications(
        user_id=str(current_user.id),
        page=page,
        limit=limit,
        unread_only=unread_only,
    )
    return {"success": True, **res, "data": res}


@notifications_router.get("/unread-count")
async def get_my_unread_notifications_count(
    current_user: CurrentUser = Depends(get_current_user),
):
    unread_count = await InfluencerDashboardService.get_unread_notification_count(str(current_user.id))
    return {"success": True, "unread_count": unread_count, "data": {"unread_count": unread_count}}


@notifications_router.post("/read-all")
@notifications_router.patch("/read-all")
async def mark_all_my_notifications_read(
    current_user: CurrentUser = Depends(get_current_user),
):
    res = await InfluencerDashboardService.mark_all_notifications_read(str(current_user.id))
    return {"success": True, **res, "data": res}


@notifications_router.get("/stream-token")
async def get_notification_stream_token(
    current_user: CurrentUser = Depends(get_current_user),
):
    sse_token = create_access_token(subject=str(current_user.id))
    return {"success": True, "token": sse_token}


@notifications_router.get("/stream")
async def stream_my_notifications(
    request: Request,
    token: Optional[str] = Query(None),
):
    """Real-time Server-Sent Events stream for user notifications (zero polling)."""
    raw_token = token
    if not raw_token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.lower().startswith("bearer "):
            raw_token = auth_header[7:].strip()
    if not raw_token:
        raw_token = request.cookies.get("access_token")
    if not raw_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

    payload = decode_access_token(raw_token)
    user_id = str(payload.get("sub") or "") if payload else ""
    if not user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

    queue = notification_stream.subscribe(user_id)

    async def event_generator():
        try:
            yield "event: connected\ndata: {}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=25.0)
                    yield frame
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            notification_stream.unsubscribe(user_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@notifications_router.get("/{notification_id}")
async def get_my_notification_detail(
    notification_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    notif = await InfluencerDashboardService.get_notification_detail(
        user_id=str(current_user.id),
        notification_id=notification_id,
    )
    return {"success": True, "notification": notif, "data": notif}


@notifications_router.patch("/{notification_id}/read")
@notifications_router.post("/{notification_id}/read")
async def mark_my_notification_read(
    notification_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    res = await InfluencerDashboardService.mark_notification_read(
        user_id=str(current_user.id),
        notification_id=notification_id,
    )
    return {"success": True, **res, "data": res}


@notifications_router.delete("/{notification_id}")
async def delete_my_notification(
    notification_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    res = await InfluencerDashboardService.delete_notification(
        user_id=str(current_user.id),
        notification_id=notification_id,
    )
    return {"success": True, **res, "data": res}


@notifications_router.delete("")
async def clear_my_notifications(
    current_user: CurrentUser = Depends(get_current_user),
):
    res = await InfluencerDashboardService.clear_all_notifications(
        user_id=str(current_user.id),
    )
    return {"success": True, **res, "data": res}

