from typing import Any, Dict

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, status
from app.schemas.website_builder import (
    CreateSessionRequest,
    SendMessageRequest,
    ReviseSiteRequest,
    FrontendSessionResponse,
    FrontendMessageResponse,
    EditWebsiteRequest,
    EditWebsiteResponse,
)

from app.services.website_builder_service import WebsiteBuilderService
from app.services.credit_service import CreditService
from app.core.database import get_database
from app.core.security import get_current_user
from app.models.user import User
from app.models.website_builder import WebsiteProject

router = APIRouter()


# ---------------------------------------------------------
# RESPONSE HELPERS
# ---------------------------------------------------------

def format_site_payload(site):

    if not site:
        return None

    website_data = getattr(site, "website_data", None) or {}

    if not isinstance(website_data, dict):
        website_data = {}

    logo = (
        website_data.get("logo")
        or getattr(site, "logo", None)
    )

    theme = (
        getattr(site, "theme", None)
        or website_data.get("theme")
        or {}
    )

    pages = (
        getattr(site, "pages", None)
        or website_data.get("pages")
        or []
    )

    if not isinstance(pages, list) or len(pages) == 0:
        return None

    return {
        "business_name": getattr(site, "business_name", None),
        "business_category": website_data.get("business_category"),
        "language": website_data.get("language") or getattr(site, "language", None),
        "template_id": getattr(site, "template_id", None) or website_data.get("template_id"),
        "template_name": website_data.get("template_name"),
        "logo": logo,
        "theme": theme,
        "pages": pages,
    }


async def get_owned_site(site_id: str, user_id: str):

    if not ObjectId.is_valid(site_id):
        raise HTTPException(
            status_code=404,
            detail="Website not found"
        )

    site = await WebsiteBuilderService.get_website(
        site_id,
        user_id
    )

    if not site:
        raise HTTPException(
            status_code=404,
            detail="Website not found"
        )

    return site


async def get_session_and_site(session_id: str, user_id: str):

    session = await WebsiteBuilderService.get_session(
        session_id,
        user_id
    )

    if not session:
        raise HTTPException(
            status_code=404,
            detail="Session not found"
        )

    site = None

    if session.website_project_id:
        site = await WebsiteBuilderService.get_website(
            str(session.website_project_id),
            user_id
        )

    # Self-healing: if session.website_project_id is missing OR points to a project with empty pages,
    # find the most recent project for this session/user that has valid pages!
    if not site or not getattr(site, "pages", None) or len(site.pages) == 0:
        p_coll = await WebsiteBuilderService.get_project_collection()
        valid_proj = await p_coll.find_one({
            "user_id": user_id,
            "session_id": session_id,
            "pages.0": {"$exists": True}
        }, sort=[("_id", -1)])
        if not valid_proj:
            valid_proj = await p_coll.find_one({
                "user_id": user_id,
                "pages.0": {"$exists": True}
            }, sort=[("_id", -1)])

        if valid_proj:
            site = WebsiteProject(**valid_proj)
            session.website_project_id = str(valid_proj["_id"])
            if session.current_step < 8:
                session.current_step = 8
            session.collected_data["onboarding_step"] = "generated"
            await WebsiteBuilderService.save_session(session)

    return session, site


# ---------------------------------------------------------
# CREATE SESSION
# ---------------------------------------------------------

@router.post(
    "/session",
    response_model=FrontendSessionResponse,
    status_code=status.HTTP_201_CREATED
)
async def create_session(
    request: CreateSessionRequest,
    current_user: User = Depends(get_current_user)
):

    session = await WebsiteBuilderService.create_session(
        str(current_user.id)
    )

    session.language = request.language or "English"

    await WebsiteBuilderService.save_session(session)

    return FrontendSessionResponse(
        sessionId=str(session.id),
        siteId=(
            str(session.website_project_id)
            if session.website_project_id
            else None
        ),
        language=session.language,
        messages=session.messages,
    )


# ---------------------------------------------------------
# GET SESSION
# ---------------------------------------------------------

@router.get(
    "/session/{session_id}",
    response_model=FrontendSessionResponse
)
async def get_session(
    session_id: str,
    current_user: User = Depends(get_current_user)
):

    session, site = await get_session_and_site(
        session_id,
        str(current_user.id)
    )

    return FrontendSessionResponse(
        sessionId=str(session.id),
        siteId=(
            str(session.website_project_id)
            if session.website_project_id
            else None
        ),
        language=session.language,
        messages=session.messages,
        generatedSiteData=format_site_payload(site),
    )


# ---------------------------------------------------------
# SEND CHAT MESSAGE
# ---------------------------------------------------------

@router.post(
    "/session/{session_id}/message",
    response_model=FrontendMessageResponse
)
async def session_message(
    session_id: str,
    request: SendMessageRequest,
    current_user: User = Depends(get_current_user),
    db=Depends(get_database),
):

    user_id = str(current_user.id)
    generated_or_revised_site = False

    try:

        data = request.data or {}

        if not isinstance(data, dict):
            data = {}

        action = data.get("action")
        generated_or_revised_site = action == "generate"

        # ---------------------------------------------
        # TEMPLATE SELECTION
        # ---------------------------------------------

        if action == "select_template":

            template_id = (
                data.get("templateId")
                or data.get("template_id")
            )

            if not template_id:
                raise HTTPException(
                    status_code=400,
                    detail="Template ID is required"
                )

            session = await WebsiteBuilderService.select_template(
                session_id,
                user_id,
                str(template_id)
            )

        # ---------------------------------------------
        # WEBSITE GENERATION
        # ---------------------------------------------

        elif action == "generate":
            await CreditService.check_credits(db, user_id, "website_builder")

            session = await WebsiteBuilderService.get_session(
                session_id,
                user_id
            )

            if not session:
                raise HTTPException(
                    status_code=404,
                    detail="Session not found"
                )

            # Ingest any business context passed in request data
            if isinstance(data, dict):
                b_name = data.get("business_name") or data.get("businessName")
                b_cat = data.get("business_category") or data.get("businessCategory") or data.get("category")
                if b_name:
                    session.collected_data["Business Name"] = b_name
                if b_cat:
                    session.collected_data["Business Category"] = b_cat
                if data.get("templateId") or data.get("template_id"):
                    t_id = data.get("templateId") or data.get("template_id")
                    session.selected_template = str(t_id)
                    session.collected_data["selected_template_id"] = str(t_id)
                if data.get("templateName") or data.get("template_name"):
                    session.collected_data["selected_template_name"] = str(data.get("templateName") or data.get("template_name"))
                if data.get("industry_details") or data.get("industryDetails"):
                    session.collected_data["industry_details"] = str(data.get("industry_details") or data.get("industryDetails"))
                if data.get("products_services") or data.get("productsServices"):
                    session.collected_data["Products/Services"] = str(data.get("products_services") or data.get("productsServices"))
                if data.get("logo"):
                    session.collected_data["Logo"] = data.get("logo")
                    session.collected_data["logo_status"] = "available"

            await WebsiteBuilderService.generate_website(session, user_id=user_id)

            session = await WebsiteBuilderService.get_session(
                session_id,
                user_id
            )

            if not session:
                raise HTTPException(
                    status_code=404,
                    detail="Session not found after generation"
                )

        # ---------------------------------------------
        # NORMAL CHAT
        # ---------------------------------------------

        else:
            if action not in ("upload_logo", "remove_logo"):
                await CreditService.check_credits(db, user_id, "website_builder")
            previous_session = await WebsiteBuilderService.get_session(
                session_id,
                user_id
            )
            previous_project_id = (
                str(previous_session.website_project_id)
                if previous_session and previous_session.website_project_id
                else None
            )
            previous_site = (
                await WebsiteBuilderService.get_website(previous_project_id, user_id)
                if previous_project_id
                else None
            )
            previous_version = getattr(previous_site, "version", None)

            response = await WebsiteBuilderService.process_chat(
                session_id=session_id,
                user_id=user_id,
                message=request.message,
                language=None,
                data=data,
            )

            session = response.session

            if not session:
                raise HTTPException(
                    status_code=500,
                    detail="Website Builder returned an invalid session"
                )
            if session.website_project_id:
                updated_site = await WebsiteBuilderService.get_website(
                    str(session.website_project_id),
                    user_id
                )
                updated_version = getattr(updated_site, "version", None)
                generated_or_revised_site = bool(
                    action not in ("upload_logo", "remove_logo")
                    and updated_site
                    and (
                        str(session.website_project_id) != previous_project_id
                        or updated_version != previous_version
                    )
                )

        # ---------------------------------------------
        # FETCH GENERATED WEBSITE
        # ---------------------------------------------

        site = None

        if session.website_project_id:

            site = await WebsiteBuilderService.get_website(
                str(session.website_project_id),
                user_id
            )

        if generated_or_revised_site:
            if not site or not getattr(site, "pages", None):
                raise HTTPException(
                    status_code=502,
                    detail="Website generation did not return a usable result."
                )
            await CreditService.deduct_credits(db, user_id, "website_builder")

            from app.services.notification_helper import notify_user
            await notify_user(
                user_id=user_id,
                notif_type="website_builder",
                title="Website Ready!",
                message="Your AI website has been generated and is ready to preview.",
                action_url="/website-builder",
                db=db,
            )

        last_message = (
            session.messages[-1]
            if session.messages
            else {}
        )

        return FrontendMessageResponse(
            message=last_message.get("content"),
            type=last_message.get("type", "text"),
            data=last_message.get("data"),
            messages=session.messages,
            siteId=(
                str(session.website_project_id)
                if session.website_project_id
                else None
            ),
            generatedSiteData=format_site_payload(site),
        )

    except HTTPException:
        raise

    except Exception:
        import logging

        logging.exception(
            "Website Builder message processing failed"
        )

        raise HTTPException(
            status_code=500,
            detail="Unable to process your Website Builder message."
        )


# ---------------------------------------------------------
# REVISE WEBSITE
# ---------------------------------------------------------


# ---------------------------------------------------------------------------
# Site revision & retrieval
# ---------------------------------------------------------------------------
@router.post("/site/{site_id}/revise")
async def revise_website(
    site_id: str,
    request: ReviseSiteRequest,
    current_user: User = Depends(get_current_user),
    db=Depends(get_database),
):

    user_id = str(current_user.id)

    try:
        await CreditService.check_credits(db, user_id, "website_builder")

        site = await WebsiteBuilderService.revise_website(
            site_id,
            user_id,
            request.instructions
        )

        if not site or not getattr(site, "pages", None):
            raise HTTPException(
                status_code=502,
                detail="Website revision did not return a usable result."
            )
        await CreditService.deduct_credits(db, user_id, "website_builder")

        return {
            "generatedSiteData": format_site_payload(site)
        }

    except HTTPException:
        raise

    except Exception:

        import logging

        logging.exception("Website revision failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to revise the website."
        )


# ---------------------------------------------------------
# CLEAR SESSION
# ---------------------------------------------------------

@router.post("/session/{session_id}/clear")
async def clear_session_data(
    session_id: str,
    current_user: User = Depends(get_current_user)
):

    session = await WebsiteBuilderService.get_session(
        session_id,
        str(current_user.id)
    )

    if not session:
        raise HTTPException(
            status_code=404,
            detail="Session not found"
        )

    import uuid

    from app.services.website_chat_assistant import _STEP_FALLBACK_VARIANTS
    import random

    session.collected_data = {}
    session.current_step = 1
    session.selected_template = None
    session.recommendations = []
    session.website_project_id = None

    fresh_greet = random.choice(_STEP_FALLBACK_VARIANTS["initial_greeting"]["en"])
    session.messages = [
        {
            "id": str(uuid.uuid4()),
            "role": "ai",
            "content": fresh_greet,
            "type": "text"
        }
    ]

    await WebsiteBuilderService.save_session(session)

    return FrontendMessageResponse(
        message=session.messages[-1]["content"],
        messages=session.messages,
        siteId=None,
    )


# ---------------------------------------------------------
# GET WEBSITE
# ---------------------------------------------------------

@router.get("/site/{site_id}")
async def get_site(
    site_id: str,
    current_user: User = Depends(get_current_user)
):

    site = await get_owned_site(
        site_id,
        str(current_user.id)
    )

    # Self-healing: if this site project doc has empty pages, check for the valid project for this user/session
    if not getattr(site, "pages", None) or len(site.pages) == 0:
        p_coll = await WebsiteBuilderService.get_project_collection()
        valid_proj = None
        if getattr(site, "session_id", None):
            valid_proj = await p_coll.find_one({
                "user_id": str(current_user.id),
                "session_id": site.session_id,
                "pages.0": {"$exists": True}
            }, sort=[("_id", -1)])
        if not valid_proj:
            valid_proj = await p_coll.find_one({
                "user_id": str(current_user.id),
                "pages.0": {"$exists": True}
            }, sort=[("_id", -1)])
        if valid_proj:
            site = WebsiteProject(**valid_proj)

    payload = format_site_payload(site)
    if not payload:
        raise HTTPException(
            status_code=404,
            detail="Website has no generated pages yet."
        )

    return {
        "id": str(site.id),
        "business_id": site.business_id,
        "business_name": site.business_name,
        "business_category": payload.get("business_category"),
        "template_id": site.template_id,
        "pages": payload["pages"],
        "theme": payload["theme"],
        "logo": payload["logo"],
    }


@router.get("/public-site/{site_id}")
async def get_public_site(site_id: str):
    """Public read-only website preview endpoint (supports shared /preview/[id] links)."""
    if not ObjectId.is_valid(site_id):
        raise HTTPException(status_code=404, detail="Website not found")

    p_coll = await WebsiteBuilderService.get_project_collection()
    doc = await p_coll.find_one({"_id": ObjectId(site_id)})
    if not doc:
        raise HTTPException(status_code=404, detail="Website not found")

    site = WebsiteProject(**doc)
    payload = format_site_payload(site)
    if not payload:
        raise HTTPException(status_code=404, detail="Website has no generated pages yet.")

    return {
        "id": str(site.id),
        "business_id": site.business_id,
        "business_name": site.business_name,
        "business_category": payload.get("business_category"),
        "template_id": site.template_id,
        "pages": payload["pages"],
        "theme": payload["theme"],
        "logo": payload["logo"],
    }


@router.get("/history")
async def get_website_history(current_user: User = Depends(get_current_user)):
    """Returns all generated websites for the authenticated user."""
    user_id = str(current_user.id)
    p_coll = await WebsiteBuilderService.get_project_collection()
    docs = (
        await p_coll.find({"user_id": user_id, "pages.0": {"$exists": True}})
        .sort("_id", -1)
        .limit(30)
        .to_list(30)
    )
    items = []
    for d in docs:
        wd = d.get("website_data") if isinstance(d.get("website_data"), dict) else {}
        pages = d.get("pages") or wd.get("pages") or []
        created_at = d.get("created_at")
        items.append({
            "id": str(d["_id"]),
            "session_id": d.get("session_id") or "",
            "business_name": d.get("business_name") or "Untitled Website",
            "business_category": wd.get("business_category") or "",
            "template_id": d.get("template_id") or wd.get("template_id") or "",
            "status": d.get("status") or "draft",
            "pages_count": len(pages) if isinstance(pages, list) else 0,
            "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at or ""),
        })
    return {"success": True, "items": items}


@router.delete("/site/{site_id}")
async def delete_site(site_id: str, current_user: User = Depends(get_current_user)):
    """Deletes a generated website project owned by the user."""
    site = await get_owned_site(site_id, str(current_user.id))
    p_coll = await WebsiteBuilderService.get_project_collection()
    await p_coll.delete_one({"_id": ObjectId(str(site.id)), "user_id": str(current_user.id)})
    return {"success": True, "message": "Website deleted from history."}


# ---------------------------------------------------------
# DIRECT WEBSITE EDIT
# ---------------------------------------------------------

@router.post(
    "/session/{session_id}/edit",
    response_model=EditWebsiteResponse
)
async def edit_website(
    session_id: str,
    request: EditWebsiteRequest,
    current_user: User = Depends(get_current_user),
    db=Depends(get_database),
):

    user_id = str(current_user.id)

    session = await WebsiteBuilderService.get_session(
        session_id,
        user_id
    )

    if not session:
        raise HTTPException(
            status_code=404,
            detail="Session not found"
        )

    await CreditService.check_credits(db, user_id, "website_builder")

    if not session.website_project_id:
        p_coll = await WebsiteBuilderService.get_project_collection()
        recent_proj = await p_coll.find_one(
            {"$or": [{"session_id": session_id}, {"user_id": user_id}]},
            sort=[("created_at", -1)]
        )
        if recent_proj:
            session.website_project_id = str(recent_proj["_id"])
            await WebsiteBuilderService.save_session(session)
        elif request.current_state and (request.current_state.get("pages") or request.current_state.get("sections")):
            from datetime import datetime, timezone
            proj_doc = {
                "user_id": user_id,
                "session_id": session_id,
                "business_name": request.current_state.get("business_name", "My Business"),
                "business_category": request.current_state.get("business_category", "Business"),
                "website_data": request.current_state,
                "theme": request.current_state.get("theme", {}),
                "created_at": datetime.now(timezone.utc),
                "updated_at": datetime.now(timezone.utc)
            }
            res = await p_coll.insert_one(proj_doc)
            session.website_project_id = str(res.inserted_id)
            await WebsiteBuilderService.save_session(session)
        else:
            raise HTTPException(
                status_code=400,
                detail="Generate a website before editing it."
            )

    edit_result = await WebsiteBuilderService.apply_website_edit(
        user_id=user_id,
        session_id=session_id,
        instruction=request.user_instruction,
        current_state=request.current_state,
    )

    if not isinstance(edit_result, dict):
        raise HTTPException(
            status_code=502,
            detail="Invalid AI edit response"
        )

    action = edit_result.get("action", "error")

    if action == "error":
        return EditWebsiteResponse(
            action="error",
            message=edit_result.get(
                "message",
                "Unable to apply website changes."
            ),
            updated_state=request.current_state,
        )

    if action == "clarification_required":
        return EditWebsiteResponse(
            action=action,
            message=edit_result.get(
                "message",
                "Please clarify this change."
            ),
            updated_state=request.current_state,
        )

    if action in ("ask_color", "chat_reply"):
        return EditWebsiteResponse(
            action=action,
            message=edit_result.get("message", "How can I help customize your website?"),
            options=edit_result.get("options", []),
            updated_state=request.current_state,
        )

    updated_state = edit_result.get("updated_state")

    if not isinstance(updated_state, dict):
        # The existing service may return action + changes rather
        # than a complete updated_state. Do not claim that it edited
        # the website if no updated state was actually produced.
        return EditWebsiteResponse(
            action="error",
            message=(
                "The AI returned edit instructions but did not "
                "return an updated website. No changes were saved."
            ),
            updated_state=request.current_state,
        )

    # ---------------------------------------------
    # PERSIST UPDATED WEBSITE
    # ---------------------------------------------

    collection = await WebsiteBuilderService.get_project_collection()

    update_fields = {
        "website_data": updated_state,
        "updated_at": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ),
    }

    if "pages" in updated_state:
        update_fields["pages"] = updated_state["pages"]

    if "theme" in updated_state:
        update_fields["theme"] = updated_state["theme"]

    result = await collection.update_one(
        {
            "_id": ObjectId(session.website_project_id),
            "user_id": user_id,
        },
        {
            "$set": update_fields,
            "$inc": {"version": 1},
        },
    )

    if result.matched_count == 0:
        raise HTTPException(
            status_code=404,
            detail="Website project not found"
        )

    await CreditService.deduct_credits(db, user_id, "website_builder")

    return EditWebsiteResponse(
        action=action,
        target=edit_result.get("target"),
        changes=edit_result.get("changes"),
        message=edit_result.get(
            "message",
            "Website updated successfully."
        ),
        updated_state=updated_state,
    )


# ---------------------------------------------------------
# RESTORE VERSION
# ---------------------------------------------------------

@router.post("/session/{session_id}/restore")
async def restore_version(
    session_id: str,
    version: int,
    current_user: User = Depends(get_current_user)
):

    session = await WebsiteBuilderService.get_session(
        session_id,
        str(current_user.id)
    )

    if not session:
        raise HTTPException(
            status_code=404,
            detail="Session not found"
        )

    raise HTTPException(
        status_code=501,
        detail="Website version restoration is not implemented yet."
    )


# ---------------------------------------------------------
# FINALIZE WEBSITE
# ---------------------------------------------------------


@router.post("/session/{session_id}/finalize")
async def finalize_website(
    session_id: str,
    current_user: User = Depends(get_current_user)
):
    from datetime import datetime, timezone

    user_id = str(current_user.id)
    session, site = await get_session_and_site(session_id, user_id)
    if not site:
        raise HTTPException(status_code=400, detail="No generated website found to finalize.")

    now = datetime.now(timezone.utc)
    session.status = "finalized"
    session.updated_at = now
    await WebsiteBuilderService.save_session(session)

    p_coll = await WebsiteBuilderService.get_project_collection()
    await p_coll.update_one(
        {"_id": ObjectId(str(site.id)), "user_id": user_id},
        {"$set": {"status": "finalized", "updated_at": now}},
    )

    return {
        "success": True,
        "site_id": str(site.id),
        "status": "finalized",
        "message": "Website finalized and locked successfully.",
    }


# ---------------------------------------------------------
# EXPORT PDF
# ---------------------------------------------------------


@router.post("/session/{session_id}/export/pdf")
async def export_website_pdf(
    session_id: str,
    current_user: User = Depends(get_current_user)
):

    session = await WebsiteBuilderService.get_session(
        session_id,
        str(current_user.id)
    )

    if not session:
        raise HTTPException(
            status_code=404,
            detail="Session not found"
        )

    if not session.website_project_id:
        raise HTTPException(
            status_code=400,
            detail="No generated website found."
        )

    download_url = await WebsiteBuilderService.generate_pdf_snapshot(
        str(session.website_project_id)
    )

    return {
        "success": True,
        "download_url": download_url,
    }


# ---------------------------------------------------------
# EXPORT ZIP
# ---------------------------------------------------------


@router.post("/session/{session_id}/export/zip")
async def export_website_zip(
    session_id: str,
    current_user: User = Depends(get_current_user)
):

    session = await WebsiteBuilderService.get_session(
        session_id,
        str(current_user.id)
    )

    if not session:
        raise HTTPException(
            status_code=404,
            detail="Session not found"
        )

    if not session.website_project_id:
        raise HTTPException(
            status_code=400,
            detail="No generated website found."
        )

    site = await WebsiteBuilderService.get_website(
        str(session.website_project_id),
        str(current_user.id)
    )

    if not site:
        raise HTTPException(
            status_code=404,
            detail="Website not found"
        )

    download_url = await WebsiteBuilderService.generate_zip_archive(
        {
            "pages": site.pages,
            "theme": site.theme,
            "business_name": site.business_name,
        },
        str(site.id)
    )

    return {
        "success": True,
        "download_url": download_url,
    }