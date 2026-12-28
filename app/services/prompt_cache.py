"""
Production-Grade Shared Prompt Cache (L1 In-Memory LRU + L2 MongoDB TTL with 30-Day Sliding Renewal).
Uses Synonym + Keyword-Fingerprint + Safe Jaccard Overlap (>= 0.80) for ₹0 repeat LLM calls.
"""

import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import logging
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

_MAX_RAM_ENTRIES = 500
_CACHE_TTL_DAYS = 30
_CACHE_TTL_SECONDS = _CACHE_TTL_DAYS * 86400
_JACCARD_THRESHOLD = 0.80

_L1_CACHE: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_INDEXES_ENSURED = False

_STOPWORDS: Set[str] = {
    "par", "pe", "me", "mein", "ko", "ka", "ki", "ke", "hai", "hain", "ho", "hu", "hoon",
    "to", "the", "in", "for", "on", "of", "and", "or", "a", "an", "is", "are", "was",
    "kya", "kar", "karu", "kare", "karne", "kro", "do", "de", "batao", "btao", "bata",
    "ek", "se", "aur", "ya", "hi", "bhi", "apne", "apni", "liye", "wala", "wali", "wale",
}

_SYNONYMS: Dict[str, str] = {
    "ig": "instagram",
    "insta": "instagram",
    "instagram": "instagram",
    "fb": "facebook",
    "facebook": "facebook",
    "li": "linkedin",
    "linkedin": "linkedin",
    "sales": "sales",
    "sale": "sales",
    "orders": "sales",
    "order": "sales",
    "bikri": "sales",
    "revenue": "sales",
    "badhayein": "grow",
    "badhaye": "grow",
    "badhane": "grow",
    "badhao": "grow",
    "boost": "grow",
    "increase": "grow",
    "grow": "grow",
    "kaise": "guide",
    "how": "guide",
    "tareeka": "guide",
    "tips": "guide",
    "tip": "guide",
    "ideas": "guide",
    "idea": "guide",
    "strategy": "guide",
    "reel": "reel",
    "reels": "reel",
    "video": "reel",
    "short": "reel",
    "post": "post",
    "posts": "post",
    "poster": "post",
    "banner": "post",
    "flyer": "post",
    "festival": "festival",
    "festive": "festival",
    "diwali": "festival",
    "holi": "festival",
    "eid": "festival",
    "navratri": "festival",
    "website": "website",
    "site": "website",
    "storefront": "website",
    "hashtag": "hashtag",
    "hashtags": "hashtag",
    "tag": "hashtag",
    "tags": "hashtag",
}

_CORE_PLATFORM_TOKENS: Set[str] = {
    "instagram", "facebook", "linkedin", "reel", "post", "website",
    "festival", "brand", "analytics", "support", "photoshoot", "ppt", "calendar",
}

_PRIVATE_OR_FOLLOWUP_MARKERS: Tuple[str, ...] = (
    "meri ", "mere ", "hamari ", "hamare ", "my ", "our ", "dukaan", "dukan",
    "shop ", "isme", "iske", "is par", "usme", "uske", "2nd", "3rd", "pichla", "upar",
)

_UNSAFE_RESPONSE_MARKERS: Tuple[str, ...] = (
    "dikkat aa rahi", "busy hai", "unauthorized", "error:", "try again",
)


def is_cacheable_query(query: str, history: Optional[List[dict]] = None) -> bool:
    """Only generic, standalone domain queries (>= 3 words, no follow-up/personal markers) are shared."""
    q = (query or "").lower().strip()
    if len(q.split()) < 3:
        return False
    padded = f" {q} "
    if any(marker in padded for marker in _PRIVATE_OR_FOLLOWUP_MARKERS):
        return False
    return True


def is_cacheable_response(text: str) -> bool:
    """Reject empty, very short, or error/fallback replies from entering the shared cache."""
    clean = (text or "").strip()
    if len(clean) < 20:
        return False
    low = clean.lower()
    if any(m in low for m in _UNSAFE_RESPONSE_MARKERS):
        return False
    return True


def build_prompt_fingerprint(query: str, language: str = "Hinglish") -> Tuple[str, Set[str], Set[str]]:
    """Normalizes query into (cache_key, token_set, core_platform_token_set)."""
    cleaned = re.sub(r"[^\w\s]", " ", (query or "").lower())
    raw_words = [w for w in cleaned.split() if w and w not in _STOPWORDS]
    mapped: List[str] = [_SYNONYMS.get(w, w) for w in raw_words]
    token_set = set(mapped)
    core_tokens = token_set & _CORE_PLATFORM_TOKENS
    lang_key = "en" if (language or "").strip().lower().startswith("en") else "hinglish"
    sorted_tokens = "|".join(sorted(token_set))
    return f"{sorted_tokens}:{lang_key}", token_set, core_tokens


def _personalize_text(text: str, brand_name: str, industry: str) -> str:
    out = text
    safe_brand = (brand_name or "").strip() or "your brand"
    safe_ind = (industry or "").strip() or "your business"
    if "{brand}" in out:
        out = out.replace("{brand}", safe_brand)
    if "{industry}" in out:
        out = out.replace("{industry}", safe_ind)
    return out


def _templatize_text(text: str, brand_name: str, industry: str) -> str:
    out = text
    b = (brand_name or "").strip()
    if b and len(b) >= 3 and b.lower() not in {"my brand", "my business", "default"}:
        out = re.sub(re.escape(b), "{brand}", out, flags=re.IGNORECASE)
    ind = (industry or "").strip()
    if ind and len(ind) >= 4 and ind.lower() not in {"general", "retail & e-commerce"}:
        out = re.sub(re.escape(ind), "{industry}", out, flags=re.IGNORECASE)
    return out


def _put_l1(cache_key: str, entry: Dict[str, Any]) -> None:
    if cache_key in _L1_CACHE:
        _L1_CACHE.move_to_end(cache_key)
    _L1_CACHE[cache_key] = entry
    while len(_L1_CACHE) > _MAX_RAM_ENTRIES:
        _L1_CACHE.popitem(last=False)


async def _ensure_indexes(db) -> None:
    global _INDEXES_ENSURED
    if _INDEXES_ENSURED or db is None:
        return
    try:
        col = db["ai_prompt_cache"]
        await col.create_index("cache_key", unique=True, background=True)
        await col.create_index("expires_at", expireAfterSeconds=0, background=True)
        _INDEXES_ENSURED = True
    except Exception as e:
        logger.debug(f"ai_prompt_cache index setup skipped: {e}")


async def _extend_ttl_bg(db, cache_key: str) -> None:
    if db is None:
        return
    try:
        now = datetime.now(timezone.utc)
        await db["ai_prompt_cache"].update_one(
            {"cache_key": cache_key},
            {
                "$inc": {"hits": 1},
                "$set": {
                    "updated_at": now,
                    "expires_at": now + timedelta(days=_CACHE_TTL_DAYS),
                },
            },
        )
    except Exception:
        pass


async def get_cached_prompt_response(
    db,
    query: str,
    language: str = "Hinglish",
    history: Optional[List[dict]] = None,
    brand_name: str = "",
    industry: str = "",
) -> Optional[Dict[str, Any]]:
    """Checks L1 RAM (exact + safe Jaccard >= 0.80) then L2 MongoDB ai_prompt_cache."""
    if not is_cacheable_query(query, history):
        return None

    cache_key, q_tokens, q_core = build_prompt_fingerprint(query, language)
    if not q_tokens:
        return None

    now_mono = time.monotonic()

    # 1. L1 RAM exact match (<1ms)
    l1_hit = _L1_CACHE.get(cache_key)
    if l1_hit and l1_hit["expires_mono"] > now_mono:
        _L1_CACHE.move_to_end(cache_key)
        l1_hit["expires_mono"] = now_mono + _CACHE_TTL_SECONDS
        asyncio.create_task(_extend_ttl_bg(db, cache_key))
        return {
            "response": _personalize_text(l1_hit["response"], brand_name, industry),
            "navigate_to": l1_hit.get("navigate_to"),
            "action_label": l1_hit.get("action_label"),
            "cache_layer": "l1_exact",
        }

    # 2. L1 RAM safe Jaccard overlap (>= 0.80 with exact core_tokens match)
    lang_suffix = cache_key.rsplit(":", 1)[-1]
    for k, entry in reversed(list(_L1_CACHE.items())):
        if entry["expires_mono"] <= now_mono:
            continue
        if not k.endswith(f":{lang_suffix}"):
            continue
        if entry["core_tokens"] != q_core:
            continue
        e_tokens = entry["tokens"]
        union_len = len(q_tokens | e_tokens)
        if union_len > 0 and (len(q_tokens & e_tokens) / union_len) >= _JACCARD_THRESHOLD:
            _L1_CACHE.move_to_end(k)
            entry["expires_mono"] = now_mono + _CACHE_TTL_SECONDS
            asyncio.create_task(_extend_ttl_bg(db, k))
            return {
                "response": _personalize_text(entry["response"], brand_name, industry),
                "navigate_to": entry.get("navigate_to"),
                "action_label": entry.get("action_label"),
                "cache_layer": "l1_jaccard",
            }

    # 3. L2 MongoDB lookup
    if db is None:
        return None
    try:
        await _ensure_indexes(db)
        now_utc = datetime.now(timezone.utc)
        doc = await db["ai_prompt_cache"].find_one(
            {"cache_key": cache_key, "expires_at": {"$gt": now_utc}},
            {"_id": 0, "response": 1, "tokens": 1, "core_tokens": 1, "navigate_to": 1, "action_label": 1},
        )
        if doc and doc.get("response"):
            _put_l1(
                cache_key,
                {
                    "response": doc["response"],
                    "tokens": set(doc.get("tokens") or q_tokens),
                    "core_tokens": set(doc.get("core_tokens") or q_core),
                    "navigate_to": doc.get("navigate_to"),
                    "action_label": doc.get("action_label"),
                    "expires_mono": now_mono + _CACHE_TTL_SECONDS,
                },
            )
            asyncio.create_task(_extend_ttl_bg(db, cache_key))
            return {
                "response": _personalize_text(doc["response"], brand_name, industry),
                "navigate_to": doc.get("navigate_to"),
                "action_label": doc.get("action_label"),
                "cache_layer": "l2_mongo",
            }
    except Exception as e:
        logger.debug(f"MongoDB prompt cache lookup skipped: {e}")

    return None


async def save_cached_prompt_response(
    db,
    query: str,
    response_text: str,
    language: str = "Hinglish",
    history: Optional[List[dict]] = None,
    brand_name: str = "",
    industry: str = "",
    navigate_to: Optional[str] = None,
    action_label: Optional[str] = None,
) -> None:
    """Saves generic LLM response into L1 RAM and L2 MongoDB ai_prompt_cache."""
    if not is_cacheable_query(query, history) or not is_cacheable_response(response_text):
        return

    cache_key, q_tokens, q_core = build_prompt_fingerprint(query, language)
    if not q_tokens:
        return

    templated = _templatize_text(response_text.strip(), brand_name, industry)
    now_mono = time.monotonic()

    _put_l1(
        cache_key,
        {
            "response": templated,
            "tokens": q_tokens,
            "core_tokens": q_core,
            "navigate_to": navigate_to,
            "action_label": action_label,
            "expires_mono": now_mono + _CACHE_TTL_SECONDS,
        },
    )

    if db is None:
        return
    try:
        await _ensure_indexes(db)
        now_utc = datetime.now(timezone.utc)
        await db["ai_prompt_cache"].update_one(
            {"cache_key": cache_key},
            {
                "$set": {
                    "cache_key": cache_key,
                    "raw_query": query.strip()[:300],
                    "tokens": sorted(q_tokens),
                    "core_tokens": sorted(q_core),
                    "language": language,
                    "response": templated,
                    "navigate_to": navigate_to,
                    "action_label": action_label,
                    "updated_at": now_utc,
                    "expires_at": now_utc + timedelta(days=_CACHE_TTL_DAYS),
                },
                "$setOnInsert": {
                    "hits": 0,
                    "created_at": now_utc,
                },
            },
            upsert=True,
        )
    except Exception as e:
        logger.debug(f"MongoDB prompt cache save skipped: {e}")
