"""API endpoints for Collaboration Management & Campaign Tracking."""

from typing import Optional
from fastapi import APIRouter, Depends, File, Query, UploadFile

from app.core.security import CurrentUser, get_current_user, require_businessman, require_influencer
from app.schemas.collaboration_workspace import (
    CampaignProgressUpdate,
    ContentReviewPayload,
    ContentSubmissionCreate,
    DeadlineUpdatePayload,
    DeliverableCreate,
    DeliverableUpdate,
    STANDARD_DELIVERABLE_TYPES,
    WorkspaceUpdatePayload,
)
from app.services.collaboration_workspace_service import CollaborationWorkspaceService

router = APIRouter(tags=["Collaboration Management & Campaign Tracking"])


# =====================================================================
# 1. DEADLINES & DELIVERABLE TYPES (STATIC PATHS FIRST)
# =====================================================================

@router.get("/marketplace/collaborations/deliverable-types")
@router.get("/collaborations/deliverable-types")
async def get_deliverable_types():
    return {"success": True, "data": STANDARD_DELIVERABLE_TYPES}


@router.get("/marketplace/collaborations/deadlines/upcoming")
@router.get("/collaborations/deadlines/upcoming")
async def get_upcoming_deadlines(current_user: CurrentUser = Depends(get_current_user)):
    role = str(getattr(current_user, "role", "") or "").lower()
    res = await CollaborationWorkspaceService.list_upcoming_deadlines(
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, **res, "data": res}


# =====================================================================
# 2. COLLABORATION WORKSPACE & CAMPAIGN DETAILS / DEADLINES
# =====================================================================

@router.get("/marketplace/collaborations/{collab_id}/workspace")
@router.get("/collaborations/{collab_id}/workspace")
@router.get("/collaborations/{collab_id}")
async def get_collaboration_workspace(
    collab_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    ws = await CollaborationWorkspaceService.get_workspace(
        collab_or_hr_id=collab_id,
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, "data": ws}


@router.patch("/marketplace/collaborations/{collab_id}/workspace")
@router.patch("/marketplace/collaborations/{collab_id}/details")
@router.patch("/marketplace/collaborations/{collab_id}/deadline")
@router.patch("/collaborations/{collab_id}/workspace")
@router.patch("/collaborations/{collab_id}/deadline")
async def update_collaboration_workspace_details(
    collab_id: str,
    payload: WorkspaceUpdatePayload,
    current_user: CurrentUser = Depends(require_businessman),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    ws = await CollaborationWorkspaceService.update_workspace_details(
        collab_or_hr_id=collab_id,
        user_id=str(current_user.id),
        user_role=role,
        payload=payload.model_dump(exclude_unset=True),
    )
    return {"success": True, "message": "Campaign workspace updated", "data": ws}


@router.put("/collaborations/{collab_id}/deadline")
@router.put("/marketplace/collaborations/{collab_id}/deadline")
async def set_collaboration_deadline(
    collab_id: str,
    payload: DeadlineUpdatePayload,
    current_user: CurrentUser = Depends(require_businessman),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    ws = await CollaborationWorkspaceService.update_workspace_details(
        collab_or_hr_id=collab_id,
        user_id=str(current_user.id),
        user_role=role,
        payload=payload.model_dump(exclude_unset=True),
    )
    return {"success": True, "message": "Deadline updated", "data": ws}


# =====================================================================
# 3. DELIVERABLES MANAGEMENT
# =====================================================================

@router.get("/marketplace/collaborations/{collab_id}/deliverables")
@router.get("/collaborations/{collab_id}/deliverables")
async def list_collaboration_deliverables(
    collab_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    res = await CollaborationWorkspaceService.list_deliverables(
        collab_or_hr_id=collab_id,
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, **res, "data": res}


@router.post("/marketplace/collaborations/{collab_id}/deliverables", status_code=201)
@router.post("/collaborations/{collab_id}/deliverables", status_code=201)
async def add_collaboration_deliverable(
    collab_id: str,
    payload: DeliverableCreate,
    current_user: CurrentUser = Depends(require_businessman),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    item = await CollaborationWorkspaceService.add_deliverable(
        collab_or_hr_id=collab_id,
        user_id=str(current_user.id),
        user_role=role,
        payload=payload.model_dump(),
    )
    return {"success": True, "message": "Deliverable added", "data": item}


@router.patch("/marketplace/collaborations/{collab_id}/deliverables/{deliverable_id}")
@router.put("/marketplace/collaborations/{collab_id}/deliverables/{deliverable_id}")
@router.patch("/collaborations/{collab_id}/deliverables/{deliverable_id}")
async def update_collaboration_deliverable(
    collab_id: str,
    deliverable_id: str,
    payload: DeliverableUpdate,
    current_user: CurrentUser = Depends(require_businessman),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    item = await CollaborationWorkspaceService.update_deliverable(
        collab_or_hr_id=collab_id,
        deliverable_id=deliverable_id,
        user_id=str(current_user.id),
        user_role=role,
        payload=payload.model_dump(exclude_unset=True),
    )
    return {"success": True, "message": "Deliverable updated", "data": item}


@router.delete("/marketplace/collaborations/{collab_id}/deliverables/{deliverable_id}")
@router.delete("/collaborations/{collab_id}/deliverables/{deliverable_id}")
async def delete_collaboration_deliverable(
    collab_id: str,
    deliverable_id: str,
    current_user: CurrentUser = Depends(require_businessman),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    res = await CollaborationWorkspaceService.delete_deliverable(
        collab_or_hr_id=collab_id,
        deliverable_id=deliverable_id,
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, **res}


# =====================================================================
# 4. CONTENT SUBMISSIONS, FILE UPLOADS & REVIEWS
# =====================================================================

@router.post("/marketplace/collaborations/{collab_id}/submissions/upload")
@router.post("/collaborations/{collab_id}/submissions/upload")
async def upload_submission_supporting_file(
    collab_id: str,
    file: UploadFile = File(...),
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    meta = await CollaborationWorkspaceService.upload_supporting_file(
        collab_or_hr_id=collab_id,
        user_id=str(current_user.id),
        user_role=role,
        file=file,
    )
    return {"success": True, "data": meta}


@router.get("/marketplace/collaborations/{collab_id}/submissions")
@router.get("/collaborations/{collab_id}/submissions")
async def list_collaboration_submissions(
    collab_id: str,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    subs = await CollaborationWorkspaceService.list_submissions(
        collab_or_hr_id=collab_id,
        user_id=str(current_user.id),
        user_role=role,
    )
    return {"success": True, "data": subs, "total": len(subs)}


@router.post("/marketplace/collaborations/{collab_id}/submissions", status_code=201)
@router.post("/marketplace/hiring/{collab_id}/submit-deliverables", status_code=201)
@router.post("/collaborations/{collab_id}/submissions", status_code=201)
async def submit_collaboration_content(
    collab_id: str,
    payload: ContentSubmissionCreate,
    current_user: CurrentUser = Depends(require_influencer),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    sub = await CollaborationWorkspaceService.submit_content(
        collab_or_hr_id=collab_id,
        user_id=str(current_user.id),
        user_role=role,
        payload=payload.model_dump(),
    )
    return {"success": True, "message": "Content submitted for review", "data": sub}


@router.post("/marketplace/collaborations/{collab_id}/submissions/{submission_id}/review")
@router.put("/marketplace/collaborations/{collab_id}/submissions/{submission_id}/review")
@router.post("/collaborations/{collab_id}/submissions/{submission_id}/review")
@router.put("/collaborations/{collab_id}/submissions/{submission_id}/review")
async def review_collaboration_submission(
    collab_id: str,
    submission_id: str,
    payload: ContentReviewPayload,
    current_user: CurrentUser = Depends(require_businessman),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    res = await CollaborationWorkspaceService.review_submission(
        collab_or_hr_id=collab_id,
        submission_id=submission_id,
        user_id=str(current_user.id),
        user_role=role,
        payload=payload.model_dump(),
    )
    return {
        "success": True,
        "message": f"Submission {res['submission']['status'].lower().replace('_', ' ')}",
        "data": res,
        "status": res["workspace"]["status"],
    }


@router.post("/marketplace/hiring/{collab_id}/review-deliverables")
@router.post("/marketplace/collaborations/{collab_id}/review")
async def review_latest_deliverables(
    collab_id: str,
    payload: ContentReviewPayload,
    current_user: CurrentUser = Depends(require_businessman),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    res = await CollaborationWorkspaceService.review_submission(
        collab_or_hr_id=collab_id,
        submission_id=None,
        user_id=str(current_user.id),
        user_role=role,
        payload=payload.model_dump(),
    )
    return {
        "success": True,
        "message": f"Submission {res['submission']['status'].lower().replace('_', ' ')}",
        "data": res,
        "status": res["workspace"]["status"],
    }


# =====================================================================
# 5. CAMPAIGN PROGRESS & ACTIVITY TIMELINE
# =====================================================================

@router.patch("/marketplace/collaborations/{collab_id}/progress")
@router.put("/marketplace/collaborations/{collab_id}/progress")
@router.patch("/collaborations/{collab_id}/progress")
async def update_campaign_progress(
    collab_id: str,
    payload: CampaignProgressUpdate,
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    ws = await CollaborationWorkspaceService.update_progress(
        collab_or_hr_id=collab_id,
        user_id=str(current_user.id),
        user_role=role,
        target_status=payload.status,
        note=payload.note,
    )
    return {"success": True, "message": f"Campaign progress updated to {ws['status']}", "data": ws}


@router.get("/marketplace/collaborations/{collab_id}/activity")
@router.get("/collaborations/{collab_id}/activity")
async def get_collaboration_activity_history(
    collab_id: str,
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: CurrentUser = Depends(get_current_user),
):
    role = str(getattr(current_user, "role", "") or "").lower()
    res = await CollaborationWorkspaceService.list_activity_history(
        collab_or_hr_id=collab_id,
        user_id=str(current_user.id),
        user_role=role,
        page=page,
        limit=limit,
    )
    return {"success": True, **res, "data": res}

