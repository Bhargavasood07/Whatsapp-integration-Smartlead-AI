from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

IntentType = Literal[
    "greeting",
    "faq",
    "shipping",
    "hours",
    "catalog",
    "delivery_areas",
    "pricing",
    "quote",
    "discount",
    "custom_order",
    "delivery_date",
    "complaint",
    "payment",
    "refund",
    "human_request",
    "abuse",
    "other",
]

SentimentType = Literal["positive", "neutral", "negative", "urgent"]
LeadScore = Literal["Hot", "Warm", "Cold"]
LeadStage = Literal["Interested", "Negotiating", "Converted", "Lost"]
FollowupStatus = Literal["pending", "scheduled", "completed", "overdue"]


class LeadDetails(BaseModel):
    client_name: str | None = None
    sender_name: str | None = None
    product_interest: str | None = None
    service_needed: str | None = None
    quantity: str | None = None
    order_size: str | None = None
    rate: str | None = None
    quality: str | None = None
    target_date: str | None = None
    delivery_through: str | None = None
    budget: str | None = None
    asks_price: bool = False
    asks_customisation: bool = False
    asks_to_order_or_pay: bool = False
    summary: str = ""
    objections: str | None = None


class GeminiAnalysis(BaseModel):
    """Structured output returned by a single Gemini call."""

    intent: IntentType = "other"
    sentiment: SentimentType = "neutral"
    keywords: list[str] = Field(default_factory=list)
    lead_details: LeadDetails = Field(default_factory=LeadDetails)
    draft_reply: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    needs_human: bool = True
    used_fact_ids: list[str] = Field(default_factory=list)


class MarketingAnalysis(BaseModel):
    """Marketing filter + text analysis for a recent thread."""

    is_marketing: bool
    intent: IntentType = "other"
    sentiment: SentimentType = "neutral"
    client_name: str | None = None
    sender_name: str | None = None
    product_interest: str | None = None
    service_needed: str | None = None
    urgency: Literal["low", "medium", "high"] = "low"
    quantity: str | None = None
    order_size: str | None = None
    rate: str | None = None
    quality: str | None = None
    target_date: str | None = None
    delivery_through: str | None = None
    asks_price: bool = False
    asks_customisation: bool = False
    asks_to_order_or_pay: bool = False
    keywords: list[str] = Field(default_factory=list)
    summary: str = ""


# API Request / Response schemas
class LoginRequest(BaseModel):
    email: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime


class PauseRequest(BaseModel):
    hours: int | None = Field(default=None, ge=1, le=168)


class ApproveDraftRequest(BaseModel):
    edited_text: str | None = None


class RejectDraftRequest(BaseModel):
    reason: str | None = None


class LeadPatchRequest(BaseModel):
    score: LeadScore | None = None
    stage: LeadStage | None = None
    source: str | None = None
    client_name: str | None = None
    sender_name: str | None = None
    product_interest: str | None = None
    service_needed: str | None = None
    quantity: str | None = None
    order_size: str | None = None
    rate: str | None = None
    quality: str | None = None
    target_date: str | None = None
    delivery_through: str | None = None
    followup_status: FollowupStatus | None = None
    notes: str | None = None
    next_followup_at: datetime | None = None


class KnowledgeCreateRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=200)
    category: str = Field(default="faq", max_length=50)
    content: str = Field(..., min_length=2)
    approved: bool = False


class KnowledgeUpdateRequest(BaseModel):
    id: UUID
    title: str | None = Field(default=None, min_length=2, max_length=200)
    category: str | None = Field(default=None, max_length=50)
    content: str | None = Field(default=None, min_length=2)
    approved: bool | None = None


class ApiStatusResponse(BaseModel):
    status: str = "ok"
    data: dict[str, Any] = Field(default_factory=dict)
