import asyncio
import logging
import re
from typing import Any, Callable, Dict, List, Optional

from app.schemas.search import GlobalSearchResponse, SearchResultItem
from app.services.business_service import BusinessService

logger = logging.getLogger(__name__)


class SearchService:
    """Runs parallel MongoDB keyword searches across user-scoped collections."""

    @staticmethod
    async def _run_query(
        db: Any,
        collection_name: str,
        mongo_filter: Dict[str, Any],
        projection: Dict[str, int],
        limit: int,
        mapper: Callable[[Dict[str, Any]], SearchResultItem],
        sort_field: Optional[str] = None,
    ) -> List[SearchResultItem]:
        """Execute a single bounded MongoDB query and map documents to SearchResultItem."""
        try:
            cursor = db[collection_name].find(mongo_filter, projection)
            if sort_field:
                cursor = cursor.sort(sort_field, -1)
            docs = await cursor.limit(limit).to_list(length=limit)
            return [mapper(doc) for doc in docs]
        except Exception as exc:
            logger.warning("Global search query failed for '%s': %s", collection_name, exc)
            return []

    @staticmethod
    def _regex_or(fields: List[str], pattern: str) -> List[Dict[str, Any]]:
        """Build a case-insensitive $or regex list across the provided field names."""
        regex = {"$regex": pattern, "$options": "i"}
        return [{field: regex} for field in fields]

    @classmethod
    async def global_search(
        cls,
        db: Any,
        current_user: Any,
        query: str,
        limit: int = 5,
    ) -> GlobalSearchResponse:
        """Search relevant collections in parallel for the authenticated user."""
        clean_query = (query or "").strip()
        if not clean_query:
            return GlobalSearchResponse(query="", total=0, groups={})

        escaped = re.escape(clean_query)
        user_id = str(getattr(current_user, "id", "") or "")
        role = str(getattr(current_user, "role", "") or "").lower()

        business_id: Optional[str] = None
        try:
            business = await BusinessService.get_business_by_owner(user_id)
            if business and getattr(business, "id", None):
                business_id = str(business.id)
        except Exception:
            business_id = None

        owner_or: List[Dict[str, Any]] = [{"user_id": user_id}, {"userId": user_id}]
        if business_id:
            owner_or.extend([{"business_id": business_id}, {"businessId": business_id}])

        tasks: Dict[str, Any] = {}

        # 1. Campaigns
        tasks["campaigns"] = cls._run_query(
            db,
            "campaigns",
            {
                "$and": [
                    {"$or": owner_or},
                    {"$or": cls._regex_or(["name", "title", "objective", "platform", "strategy"], escaped)},
                ]
            },
            {"_id": 1, "name": 1, "title": 1, "objective": 1, "platform": 1},
            limit,
            lambda doc: SearchResultItem(
                id=str(doc["_id"]),
                title=doc.get("name") or doc.get("title") or "Untitled Campaign",
                subtitle=doc.get("platform") or doc.get("objective") or "Campaign",
                type="campaign",
                route="/ai-calendar",
            ),
            sort_field="createdAt",
        )

        # 2. Festival Campaigns
        if business_id:
            tasks["festivals"] = cls._run_query(
                db,
                "festival_campaigns",
                {
                    "$and": [
                        {"business_id": business_id},
                        {"$or": cls._regex_or(["festival_name", "title", "theme"], escaped)},
                    ]
                },
                {"_id": 1, "festival_name": 1, "title": 1, "festival_date": 1},
                limit,
                lambda doc: SearchResultItem(
                    id=str(doc["_id"]),
                    title=doc.get("festival_name") or doc.get("title") or "Festival Campaign",
                    subtitle=doc.get("festival_date") or "Festival Engine",
                    type="festival",
                    route="/festivals",
                ),
            )

        # 3. Generated Content / Posts
        tasks["content"] = cls._run_query(
            db,
            "contents",
            {
                "$and": [
                    {"$or": owner_or},
                    {"$or": cls._regex_or(["topic", "title", "caption", "primary_text", "platform", "content_type"], escaped)},
                ]
            },
            {"_id": 1, "topic": 1, "title": 1, "caption": 1, "platform": 1, "content_type": 1},
            limit,
            lambda doc: SearchResultItem(
                id=str(doc["_id"]),
                title=doc.get("title") or doc.get("topic") or (doc.get("caption") or "")[:60] or "AI Content",
                subtitle=" • ".join(filter(None, [doc.get("platform"), doc.get("content_type")])) or "Content",
                type="content",
                route="/content",
            ),
            sort_field="created_at",
        )

        # 4. Influencers (for businesses) or Businesses (for influencers)
        if role == "influencer":
            tasks["opportunities"] = cls._run_query(
                db,
                "businesses",
                {"$or": cls._regex_or(["business_name", "name", "industry", "category", "city"], escaped)},
                {"_id": 1, "business_name": 1, "name": 1, "industry": 1, "category": 1},
                limit,
                lambda doc: SearchResultItem(
                    id=str(doc["_id"]),
                    title=doc.get("business_name") or doc.get("name") or "Brand Opportunity",
                    subtitle=doc.get("industry") or doc.get("category") or "Business",
                    type="business",
                    route="/influencer/opportunities",
                ),
            )
        else:
            tasks["influencers"] = cls._run_query(
                db,
                "influencer_profiles",
                {"$or": cls._regex_or(["full_name", "name", "username", "handle", "niche", "category", "city"], escaped)},
                {"_id": 1, "full_name": 1, "name": 1, "username": 1, "handle": 1, "niche": 1, "city": 1},
                limit,
                lambda doc: SearchResultItem(
                    id=str(doc["_id"]),
                    title=doc.get("full_name") or doc.get("name") or doc.get("username") or "Creator",
                    subtitle=" • ".join(filter(None, [doc.get("niche"), doc.get("city")])) or doc.get("handle") or "Influencer",
                    type="influencer",
                    route="/influencers",
                ),
            )

        # 5. Conversations / Chats
        chat_route = "/influencer/chats" if role == "influencer" else "/influencers"
        tasks["chats"] = cls._run_query(
            db,
            "conversations",
            {
                "$and": [
                    {
                        "$or": [
                            {"participants": user_id},
                            {"business_user_id": user_id},
                            {"influencer_user_id": user_id},
                            {"user_id": user_id},
                        ]
                    },
                    {
                        "$or": cls._regex_or(
                            ["participant_name", "business_name", "influencer_name", "last_message"],
                            escaped,
                        )
                    },
                ]
            },
            {"_id": 1, "participant_name": 1, "business_name": 1, "influencer_name": 1, "last_message": 1},
            limit,
            lambda doc: SearchResultItem(
                id=str(doc["_id"]),
                title=(
                    doc.get("influencer_name")
                    or doc.get("business_name")
                    or doc.get("participant_name")
                    or "Conversation"
                ),
                subtitle=(doc.get("last_message") or "")[:60] or "Chat",
                type="chat",
                route=chat_route,
            ),
            sort_field="updated_at",
        )

        keys = list(tasks.keys())
        results = await asyncio.gather(*tasks.values())

        groups: Dict[str, List[SearchResultItem]] = {}
        total = 0
        for key, items in zip(keys, results):
            if items:
                groups[key] = items
                total += len(items)

        return GlobalSearchResponse(
            success=True,
            query=clean_query,
            total=total,
            groups=groups,
        )
