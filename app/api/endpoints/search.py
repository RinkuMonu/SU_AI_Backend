from fastapi import APIRouter, Depends, Query

from app.core.database import get_database
from app.core.security import get_current_user
from app.schemas.search import GlobalSearchResponse
from app.services.search_service import SearchService

router = APIRouter()


@router.get("", response_model=GlobalSearchResponse)
async def global_search(
    q: str = Query(..., min_length=1, max_length=100, description="Search keyword"),
    limit: int = Query(5, ge=1, le=20, description="Max results per category"),
    current_user=Depends(get_current_user),
):
    """Run a parallel keyword search across user-accessible modules."""
    db = get_database()
    return await SearchService.global_search(db=db, current_user=current_user, query=q, limit=limit)
