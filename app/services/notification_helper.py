"""Shared non-blocking in-app notification helper backed by `user_notifications`."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from app.services.influencer_dashboard_service import InfluencerDashboardService

logger = logging.getLogger(__name__)


async def notify_user(
    user_id: Optional[str],
    notif_type: str,
    title: str,
    message: str,
    action_url: Optional[str] = None,
    dedupe_key: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
    db: Any = None,
) -> Optional[Dict[str, Any]]:
    """Create a user notification safely without failing the caller on error."""
    if not user_id:
        return None
    try:
        return await InfluencerDashboardService.create_notification_idempotent(
            user_id=str(user_id),
            notif_type=notif_type,
            title=title,
            message=message,
            dedupe_key=dedupe_key,
            action_url=action_url,
            meta=meta,
            db=db,
        )
    except Exception as exc:
        logger.warning("Failed to create notification (%s) for user %s: %s", notif_type, user_id, exc)
        return None
