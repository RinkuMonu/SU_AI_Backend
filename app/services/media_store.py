import logging
import os
from datetime import datetime, timezone
from typing import Optional
from bson.binary import Binary
from app.core.database import get_database

logger = logging.getLogger(__name__)

# Cap stored assets cleanly under MongoDB's 16MB document ceiling
MAX_STORED_BYTES = 4 * 1024 * 1024


def normalize_upload_rel_path(url_or_path: Optional[str]) -> Optional[str]:
    """Extracts a safe forward-slash relative path inside `uploads/`."""
    if not url_or_path or not isinstance(url_or_path, str):
        return None
    val = url_or_path.strip().split("?")[0]
    if "uploads/" in val:
        rel = val.split("uploads/", 1)[-1].lstrip("/\\")
    else:
        rel = val.lstrip("/\\")
    rel = rel.replace("\\", "/")
    if not rel or ".." in rel.split("/"):
        return None
    return rel


async def save_media_to_db(
    rel_path: str,
    data: bytes,
    content_type: Optional[str] = None,
) -> bool:
    """Persists uploaded or generated media bytes into MongoDB `media_assets` for cross-machine sync."""
    rel = normalize_upload_rel_path(rel_path)
    if not rel or not data or len(data) > MAX_STORED_BYTES:
        return False
    try:
        db = get_database()
        if db is None:
            return False
        await db["media_assets"].update_one(
            {"_id": rel},
            {
                "$set": {
                    "data": Binary(data),
                    "content_type": content_type,
                    "size": len(data),
                    "updated_at": datetime.now(timezone.utc),
                }
            },
            upsert=True,
        )
        return True
    except Exception as e:
        logger.warning(f"media_store save skipped for {rel}: {e}")
        return False


async def save_file_to_db(local_path: str, content_type: Optional[str] = None) -> bool:
    """Reads a local file inside `uploads/` and mirrors it into MongoDB `media_assets`."""
    rel = normalize_upload_rel_path(local_path)
    if not rel or not os.path.isfile(local_path):
        return False
    try:
        if os.path.getsize(local_path) > MAX_STORED_BYTES:
            return False
        with open(local_path, "rb") as f:
            return await save_media_to_db(rel, f.read(), content_type=content_type)
    except Exception as e:
        logger.warning(f"media_store file mirror skipped for {rel}: {e}")
        return False


async def restore_media_from_db(url_or_path: str) -> Optional[str]:
    """
    Restores a missing `uploads/...` file from MongoDB `media_assets` onto local disk
    so teammates pulling from Git get full access to shared brand/product assets.
    """
    rel = normalize_upload_rel_path(url_or_path)
    if not rel:
        return None
    local_path = os.path.join(os.getcwd(), "uploads", *rel.split("/"))
    if os.path.isfile(local_path) and os.path.getsize(local_path) > 0:
        return local_path
    try:
        db = get_database()
        if db is None:
            return None
        doc = await db["media_assets"].find_one({"_id": rel})
        if not doc or not doc.get("data"):
            return None
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        with open(local_path, "wb") as f:
            f.write(bytes(doc["data"]))
        logger.info(f"Restored shared upload asset from MongoDB: {rel}")
        return local_path
    except Exception as e:
        logger.warning(f"media_store restore failed for {rel}: {e}")
        return None
