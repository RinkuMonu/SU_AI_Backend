from fastapi import APIRouter, Depends, HTTPException, Body
from typing import List, Any, Dict
from app.core.security import require_admin, CurrentUser
from app.core.database import get_database
from app.schemas.admin import AdminDashboardOverview
from app.services.admin_dashboard_service import AdminDashboardService

router = APIRouter()


@router.get("/dashboard/overview", response_model=AdminDashboardOverview)
async def get_dashboard_overview(current_user: CurrentUser = Depends(require_admin)):
    overview = await AdminDashboardService.get_full_dashboard_overview()
    return AdminDashboardOverview(**overview)


@router.get("/users")
async def get_all_users(current_user: CurrentUser = Depends(require_admin)) -> Any:
    return await AdminDashboardService.get_enriched_users()


@router.get("/users/{user_id}")
async def get_user_detail(user_id: str, current_user: CurrentUser = Depends(require_admin)) -> Any:
    user = await AdminDashboardService.get_enriched_user_detail(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@router.get("/businesses")
async def get_all_businesses(current_user: CurrentUser = Depends(require_admin)) -> Any:
    return await AdminDashboardService.get_recent_businesses(limit=200)


@router.get("/ai-analytics")
async def get_admin_ai_analytics(current_user: CurrentUser = Depends(require_admin)) -> Any:
    from app.core.config import settings
    analytics = await AdminDashboardService.get_ai_analytics()
    return {
        **analytics,
        "config": {
            "provider": "openai",
            "text_model": getattr(settings, "OPENAI_TEXT_MODEL", "gpt-4.1-mini"),
            "image_model": getattr(settings, "OPENAI_IMAGE_MODEL", "gpt-image-1-mini"),
            "reasoning_model": getattr(settings, "OPENAI_REASONING_MODEL", "gpt-4.1-mini"),
        },
    }


@router.get("/billing/overview")
async def get_admin_billing_overview(current_user: CurrentUser = Depends(require_admin)) -> Any:
    return await AdminDashboardService.get_billing_overview()


@router.get("/security/overview")
async def get_admin_security_overview(current_user: CurrentUser = Depends(require_admin)) -> Any:
    return await AdminDashboardService.get_security_and_activity(limit=30)


@router.post("/security/audit")
async def create_admin_security_audit(
    payload: Dict[str, Any] = Body(...),
    current_user: CurrentUser = Depends(require_admin),
) -> Any:
    return await AdminDashboardService.record_admin_audit(payload)


@router.get("/ai-config")
async def get_admin_ai_config(current_user: CurrentUser = Depends(require_admin)) -> Any:
    """
    Returns active centralized OpenAI model configuration.
    Strictly never exposes the OPENAI_API_KEY.
    """
    from app.core.config import settings
    return {
        "provider": "openai",
        "text_model": getattr(settings, "OPENAI_TEXT_MODEL", "gpt-4.1-mini"),
        "image_model": getattr(settings, "OPENAI_IMAGE_MODEL", "gpt-image-1-mini"),
        "reasoning_model": getattr(settings, "OPENAI_REASONING_MODEL", "gpt-4.1-mini"),
        "models": {
            "text": getattr(settings, "OPENAI_TEXT_MODEL", "gpt-4.1-mini"),
            "image": getattr(settings, "OPENAI_IMAGE_MODEL", "gpt-image-1-mini"),
            "vision": getattr(settings, "OPENAI_TEXT_MODEL", "gpt-4.1-mini"),
            "analysis": getattr(settings, "OPENAI_TEXT_MODEL", "gpt-4.1-mini"),
            "agent": getattr(settings, "OPENAI_TEXT_MODEL", "gpt-4.1-mini")
        }
    }


@router.post("/ai-test")
async def test_admin_ai_connectivity(current_user: CurrentUser = Depends(require_admin)) -> Any:
    """
    Validates OpenAI API connectivity without exposing credentials.
    """
    import time
    from app.core.config import settings
    from app.ai.factory import AIProviderFactory
    from fastapi import HTTPException, status

    if not getattr(settings, "OPENAI_API_KEY", None):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="OPENAI_API_KEY is not configured on the server."
        )

    t0 = time.time()
    try:
        provider = AIProviderFactory.get_provider(preferred="openai", tier="fast")
        res = await provider.generate_text("Reply with 'OK'", max_tokens=10)
        elapsed_ms = round((time.time() - t0) * 1000, 2)
        return {
            "success": True,
            "provider": "openai",
            "model": getattr(settings, "OPENAI_TEXT_MODEL", "gpt-4.1-mini"),
            "status": "connected",
            "latency_ms": elapsed_ms,
            "response": res.get("text", "").strip()
        }
    except Exception as e:
        elapsed_ms = round((time.time() - t0) * 1000, 2)
        err_msg = str(e)
        from app.ai.providers.openai_provider import sanitize_secrets
        return {
            "success": False,
            "provider": "openai",
            "status": "connection_error",
            "latency_ms": elapsed_ms,
            "error": sanitize_secrets(err_msg)
        }
