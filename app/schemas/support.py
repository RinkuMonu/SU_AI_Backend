"""Pydantic schemas for the unified multi-role Support Center (Business, Influencer & Admin)."""

from typing import Any, Dict, List, Optional
from pydantic import AliasChoices, BaseModel, Field


class SupportAttachment(BaseModel):
    url: str = Field(..., min_length=1, max_length=1200)
    filename: Optional[str] = Field(None, max_length=260)
    mime_type: Optional[str] = Field(None, max_length=120)
    size_bytes: Optional[int] = Field(None, ge=0)


class SupportConversationCreate(BaseModel):
    subject: str = Field(..., min_length=3, max_length=220)
    related_feature: str = Field(default="General Support", max_length=120)
    message: str = Field(
        ...,
        min_length=1,
        max_length=4000,
        validation_alias=AliasChoices("message", "description", "text"),
    )
    attachments: List[SupportAttachment] = Field(default_factory=list)


class SupportMessageCreate(BaseModel):
    text: Optional[str] = Field(
        None,
        max_length=4000,
        validation_alias=AliasChoices("text", "message"),
    )
    attachments: List[SupportAttachment] = Field(default_factory=list)


class SupportResolvePayload(BaseModel):
    rating: Optional[int] = Field(None, ge=1, le=5)
    feedback: Optional[str] = Field(None, max_length=1000)


class SupportReopenPayload(BaseModel):
    reason: Optional[str] = Field(None, max_length=1000)

