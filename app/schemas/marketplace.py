"""Pydantic schemas for the Business-Influencer Marketplace Connection System."""

from typing import Any, Dict, List, Optional
from pydantic import AliasChoices, BaseModel, Field


CANONICAL_COLLABORATION_STATUSES = {
    "PENDING",
    "ACCEPTED",
    "DECLINED",
    "NEGOTIATION",
    "CANCELLED",
    "IN_PROGRESS",
    "COMPLETED",
}


class CollaborationRequestCreate(BaseModel):
    influencer_id: str = Field(..., min_length=1, max_length=100)
    campaign_id: Optional[str] = Field(None, max_length=100)
    campaign_title: Optional[str] = Field(
        None,
        max_length=200,
        validation_alias=AliasChoices("campaign_title", "campaign_name", "title"),
    )
    campaign_description: Optional[str] = Field(
        None,
        max_length=3000,
        validation_alias=AliasChoices(
            "campaign_description", "campaign_objectives", "description", "product_or_service"
        ),
    )
    product_or_service: Optional[str] = Field(None, max_length=500)
    deliverables: List[str] = Field(default_factory=list)
    proposed_budget: float = Field(
        default=0.0,
        ge=0,
        le=100_000_000,
        validation_alias=AliasChoices("proposed_budget", "proposed_compensation", "budget"),
    )
    currency: str = Field(default="INR", max_length=10)
    expected_timeline: Optional[str] = Field(None, max_length=200)
    start_date: Optional[str] = Field(None, max_length=60)
    end_date: Optional[str] = Field(None, max_length=60)
    additional_requirements: Optional[str] = Field(
        None,
        max_length=2000,
        validation_alias=AliasChoices(
            "additional_requirements", "special_instructions", "revision_requirements", "requirements"
        ),
    )
    social_platform: Optional[str] = Field(None, max_length=50)
    platforms: List[str] = Field(default_factory=list)


class InfluencerRespondPayload(BaseModel):
    action: str = Field(..., min_length=1, max_length=40)
    proposed_budget: Optional[float] = Field(
        None,
        ge=0,
        le=100_000_000,
        validation_alias=AliasChoices("proposed_budget", "counter_budget", "revised_budget"),
    )
    proposed_terms: Optional[str] = Field(
        None,
        max_length=2000,
        validation_alias=AliasChoices("proposed_terms", "terms", "counter_terms"),
    )
    proposed_deliverables: Optional[List[str]] = None
    proposed_timeline: Optional[str] = Field(None, max_length=200)
    note: Optional[str] = Field(
        None,
        max_length=1500,
        validation_alias=AliasChoices("note", "message", "reason"),
    )


class BusinessRespondPayload(BaseModel):
    action: str = Field(..., min_length=1, max_length=40)
    proposed_budget: Optional[float] = Field(
        None,
        ge=0,
        le=100_000_000,
        validation_alias=AliasChoices("proposed_budget", "agreed_budget", "counter_budget"),
    )
    proposed_terms: Optional[str] = Field(
        None,
        max_length=2000,
        validation_alias=AliasChoices("proposed_terms", "terms"),
    )
    proposed_deliverables: Optional[List[str]] = None
    proposed_timeline: Optional[str] = Field(None, max_length=200)
    note: Optional[str] = Field(
        None,
        max_length=1500,
        validation_alias=AliasChoices("note", "message", "reason"),
    )


class StatusTransitionPayload(BaseModel):
    status: str = Field(..., min_length=1, max_length=40)
    proposed_budget: Optional[float] = Field(None, ge=0, le=100_000_000)
    proposed_terms: Optional[str] = Field(None, max_length=2000)
    proposed_deliverables: Optional[List[str]] = None
    proposed_timeline: Optional[str] = Field(None, max_length=200)
    note: Optional[str] = Field(None, max_length=1500)


class MarketplaceChatMessageCreate(BaseModel):
    message: Optional[str] = Field(
        None,
        max_length=4000,
        validation_alias=AliasChoices("message", "text"),
    )
    attachments: List[Dict[str, Any]] = Field(default_factory=list)

