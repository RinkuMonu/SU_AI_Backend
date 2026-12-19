from typing import Dict, List, Optional
from pydantic import BaseModel, Field


class SearchResultItem(BaseModel):
    """Single normalized search result item returned across all searchable modules."""

    id: str
    title: str
    subtitle: Optional[str] = None
    type: str
    route: str


class GlobalSearchResponse(BaseModel):
    """Grouped global search response across user-accessible collections."""

    success: bool = True
    query: str
    total: int = 0
    groups: Dict[str, List[SearchResultItem]] = Field(default_factory=dict)
