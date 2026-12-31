"""MongoDB-backed context & visual cache for PPT Maker (reduces OpenAI text + image cost)."""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image

from tools.ppt_maker.core.config import get_settings
from tools.ppt_maker.schemas.ppt_schemas import PPTGenerationRequest

logger = logging.getLogger(__name__)

_STOP_WORDS = {
    "a", "an", "the", "and", "or", "for", "with", "on", "in", "of", "to", "by",
    "from", "at", "into", "over", "under", "near", "clean", "sleek", "modern",
    "editorial", "photograph", "photo", "render", "style", "high", "quality",
    "single", "unified", "scene", "image", "slide", "background",
}


def _normalize_topic_for_cache(topic: str, description: str) -> str:
    combined = f"{topic or ''} {description or ''}".strip().lower()
    combined = re.sub(
        r"^(?:create|make|generate|build|design)\s+(?:an?\s+)?(?:\d{1,2}[-\s]?slides?\s+)?(?:presentation|ppt|deck|slides?)\s+(?:on|about|for)\s+",
        "",
        combined,
    )
    combined = re.sub(r"\s+", " ", combined).strip()
    return combined


def extract_visual_keywords(query: str) -> List[str]:
    """Extract normalized content keywords from an `image_query` string."""
    tokens = re.findall(r"[a-z0-9]{3,}", (query or "").lower())
    seen: set[str] = set()
    keywords: List[str] = []
    for tok in tokens:
        if tok in _STOP_WORDS or tok in seen:
            continue
        seen.add(tok)
        keywords.append(tok)
    return keywords[:12]


class PPTCacheService:
    """Safe MongoDB cache for OpenAI slide contexts and generated slide visuals."""

    _indexes_ensured = False

    def __init__(self) -> None:
        settings = get_settings()
        self.shared_assets_dir = settings.tools_dir / "shared_assets"
        self.shared_assets_dir.mkdir(parents=True, exist_ok=True)

    def _get_db(self):
        try:
            from app.core.database import db_manager

            return db_manager.db
        except Exception:
            return None

    async def _ensure_indexes(self, db) -> None:
        if PPTCacheService._indexes_ensured or db is None:
            return
        try:
            await db["ppt_context_cache"].create_index("request_hash", unique=True)
            await db["ppt_context_cache"].create_index("expires_at", expireAfterSeconds=0)
            await db["ppt_visual_cache"].create_index("query_hash", unique=True)
            await db["ppt_visual_cache"].create_index("keywords")
            await db["ppt_visual_cache"].create_index("expires_at", expireAfterSeconds=0)
            PPTCacheService._indexes_ensured = True
        except Exception as exc:
            logger.debug("PPT cache index setup skipped: %s", exc)

    def build_context_hash(self, request: PPTGenerationRequest) -> str:
        """Hash content-defining fields only (excludes theme/style/ratio/brand so design switches are free)."""
        norm_topic = _normalize_topic_for_cache(request.topic, request.description)
        parts = [
            norm_topic,
            (request.presentation_type or "").strip().lower(),
            str(request.number_of_slides or 7),
            (request.language or "English").strip().lower(),
            (request.tone or "").strip().lower(),
            (request.content_density or "Balanced").strip().lower(),
            "notes:1" if request.include_speaker_notes else "notes:0",
            "charts:1" if request.include_charts else "charts:0",
            "tables:1" if request.include_tables else "tables:0",
            (request.key_focus_points or "").strip().lower(),
        ]
        raw = "|".join(parts)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def get_cached_context(
        self, request: PPTGenerationRequest
    ) -> tuple[Dict[str, Any], str] | None:
        """Return `(raw_context_dict, cached_model_name)` on hit, or `None`."""
        db = self._get_db()
        if db is None:
            return None
        try:
            await self._ensure_indexes(db)
            req_hash = self.build_context_hash(request)
            doc = await db["ppt_context_cache"].find_one({"request_hash": req_hash})
            if not doc or not isinstance(doc.get("context"), dict):
                return None
            await db["ppt_context_cache"].update_one(
                {"_id": doc["_id"]},
                {
                    "$inc": {"hit_count": 1},
                    "$set": {"last_used_at": datetime.now(timezone.utc)},
                },
            )
            return doc["context"], str(doc.get("model") or "gpt-4.1-mini")
        except Exception as exc:
            logger.debug("PPT context cache lookup skipped: %s", exc)
            return None

    async def save_cached_context(
        self,
        request: PPTGenerationRequest,
        raw_context: Dict[str, Any],
        model_name: str,
    ) -> None:
        """Persist live OpenAI deck context in MongoDB with a 30-day TTL."""
        db = self._get_db()
        if db is None or not isinstance(raw_context, dict):
            return
        try:
            await self._ensure_indexes(db)
            req_hash = self.build_context_hash(request)
            now = datetime.now(timezone.utc)
            await db["ppt_context_cache"].update_one(
                {"request_hash": req_hash},
                {
                    "$set": {
                        "request_hash": req_hash,
                        "topic": request.topic[:160],
                        "presentation_type": request.presentation_type,
                        "model": model_name,
                        "context": raw_context,
                        "last_used_at": now,
                        "expires_at": now + timedelta(days=30),
                    },
                    "$setOnInsert": {"created_at": now, "hit_count": 1},
                },
                upsert=True,
            )
        except Exception as exc:
            logger.debug("PPT context cache save skipped: %s", exc)

    def _visual_hash(self, query: str, theme_mode: str) -> str:
        keywords = sorted(extract_visual_keywords(query))
        basis = "|".join(keywords) if keywords else (query or "").strip().lower()
        return hashlib.sha256(f"{theme_mode}:{basis}".encode("utf-8")).hexdigest()

    async def get_cached_visual(
        self, query: str, theme_mode: str
    ) -> Image.Image | None:
        """Look up exact or >=70%-keyword-matching cached visual in MongoDB + shared_assets."""
        db = self._get_db()
        if db is None:
            return None
        try:
            await self._ensure_indexes(db)
            q_hash = self._visual_hash(query, theme_mode)
            doc = await db["ppt_visual_cache"].find_one(
                {"query_hash": q_hash, "theme_mode": theme_mode}
            )
            if not doc:
                keywords = extract_visual_keywords(query)
                if len(keywords) >= 2:
                    cursor = db["ppt_visual_cache"].find(
                        {"theme_mode": theme_mode, "keywords": {"$in": keywords}}
                    ).sort("hit_count", -1).limit(12)
                    kw_set = set(keywords)
                    best_score = 0.0
                    async for cand in cursor:
                        cand_kws = set(cand.get("keywords") or [])
                        if not cand_kws:
                            continue
                        overlap = len(kw_set & cand_kws)
                        score = overlap / max(len(kw_set), len(cand_kws))
                        if overlap >= 2 and score >= 0.70 and score > best_score:
                            fpath = Path(str(cand.get("file_path") or ""))
                            if fpath.is_file():
                                best_score = score
                                doc = cand
            if not doc:
                return None

            img_path = Path(str(doc.get("file_path") or ""))
            if not img_path.is_file():
                return None

            await db["ppt_visual_cache"].update_one(
                {"_id": doc["_id"]},
                {
                    "$inc": {"hit_count": 1},
                    "$set": {"last_used_at": datetime.now(timezone.utc)},
                },
            )
            return Image.open(img_path).convert("RGB")
        except Exception as exc:
            logger.debug("PPT visual cache lookup skipped: %s", exc)
            return None

    async def save_cached_visual(
        self, query: str, theme_mode: str, img: Image.Image
    ) -> None:
        """Save newly generated AI visual to `shared_assets/` and index it in MongoDB."""
        db = self._get_db()
        try:
            q_hash = self._visual_hash(query, theme_mode)
            shared_path = self.shared_assets_dir / f"vis_{q_hash[:16]}_{uuid.uuid4().hex[:4]}.png"
            img.save(shared_path, format="PNG")
            if db is None:
                return
            await self._ensure_indexes(db)
            now = datetime.now(timezone.utc)
            await db["ppt_visual_cache"].update_one(
                {"query_hash": q_hash},
                {
                    "$set": {
                        "query_hash": q_hash,
                        "query": query[:200],
                        "keywords": extract_visual_keywords(query),
                        "theme_mode": theme_mode,
                        "file_path": str(shared_path),
                        "last_used_at": now,
                        "expires_at": now + timedelta(days=60),
                    },
                    "$setOnInsert": {"created_at": now, "hit_count": 1},
                },
                upsert=True,
            )
        except Exception as exc:
            logger.debug("PPT visual cache save skipped: %s", exc)
