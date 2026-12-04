"""Pydantic schemas for Collaboration Management & Campaign Tracking."""

from typing import Any, Dict, List, Optional
from pydantic import AliasChoices, BaseModel, Field


CAMPAIGN_TRACKING_STATUSES = {
    "ACCEPTED",
    "IN_PROGRESS",
    "CONTENT_PENDING",
    "SUBMITTED",
    "UNDER_REVIEW",
    "REVISION_REQUESTED",
    "APPROVED",
    "COMPLETED",
    "CANCELLED",
}

STANDARD_DELIVERABLE_TYPES = [
    "Instagram Post",
    "Instagram Reel",
    "Story",
    "Product Photography",
    "Promotional Video",
    "YouTube Short",
    "Custom",
]


class SupportingFileSchema(BaseModel):
    url: str = Field(..., min_length=1, max_length=1200)
    filename: Optional[str] = Field(None, max_length=260)
    mime_type: Optional[str] = Field(None, max_length=120)
    size_bytes: Optional[int] = Field(None, ge=0)


class DeliverableCreate(BaseModel):
    title: str = Field(..., min_length=2, max_length=180)
    type: str = Field(default="Custom", max_length=80)
    description: Optional[str] = Field(None, max_length=1500)
    platform: Optional[str] = Field(default="Instagram", max_length=60)
    due_date: Optional[str] = Field(
        None,
        max_length=60,
        validation_alias=AliasChoices("due_date", "deadline"),
    )


class DeliverableUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=2, max_length=180)
    type: Optional[str] = Field(None, max_length=80)
    description: Optional[str] = Field(None, max_length=1500)
    platform: Optional[str] = Field(None, max_length=60)
    due_date: Optional[str] = Field(
        None,
        max_length=60,
        validation_alias=AliasChoices("due_date", "deadline"),
    )


class WorkspaceUpdatePayload(BaseModel):
    campaign_title: Optional[str] = Field(None, min_length=3, max_length=200)
    campaign_description: Optional[str] = Field(None, max_length=3000)
    additional_requirements: Optional[str] = Field(None, max_length=2000)
    start_date: Optional[str] = Field(None, max_length=60)
    deadline: Optional[str] = Field(
        None,
        max_length=60,
        validation_alias=AliasChoices("deadline", "end_date"),
    )
    reason: Optional[str] = Field(None, max_length=500)


class DeadlineUpdatePayload(BaseModel):
    start_date: Optional[str] = Field(None, max_length=60)
    deadline: Optional[str] = Field(
        None,
        max_length=60,
        validation_alias=AliasChoices("deadline", "end_date"),
    )
    reason: Optional[str] = Field(None, max_length=500)


class ContentSubmissionCreate(BaseModel):
    deliverable_id: Optional[str] = Field(None, max_length=100)
    content_type: str = Field(default="reel", max_length=60)
    media_url: Optional[str] = Field(None, max_length=1200)
    live_links: List[str] = Field(default_factory=list)
    supporting_files: List[SupportingFileSchema] = Field(default_factory=list)
    caption: Optional[str] = Field(None, max_length=2200)
    hashtags: Optional[str] = Field(None, max_length=500)
    platform: Optional[str] = Field(default="Instagram", max_length=60)
    notes: Optional[str] = Field(None, max_length=2000)
    live_url: Optional[str] = Field(None, max_length=1200)


class ContentReviewPayload(BaseModel):
    action: str = Field(
        ...,
        min_length=1,
        max_length=40,
        validation_alias=AliasChoices("action", "status", "decision"),
    )
    feedback: Optional[str] = Field(
        None,
        max_length=2000,
        validation_alias=AliasChoices("feedback", "review_notes", "notes", "reason"),
    )
    deliverable_id: Optional[str] = Field(None, max_length=100)


class CampaignProgressUpdate(BaseModel):
    status: str = Field(..., min_length=1, max_length=40)
    note: Optional[str] = Field(None, max_length=1000)

