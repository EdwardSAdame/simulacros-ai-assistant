# Backend: simulacros-ai-assistant
# File: src/schemas/insight_schemas.py

from enum import Enum
from typing import List

from pydantic import BaseModel, ConfigDict, Field


class UserSentiment(str, Enum):
    positive = "positive"
    neutral = "neutral"
    mixed = "mixed"
    frustrated = "frustrated"
    negative = "negative"


class FrictionCategory(str, Enum):
    capability_gap = "capability_gap"
    misunderstood_intent = "misunderstood_intent"
    unclear_or_incomplete_explanation = "unclear_or_incomplete_explanation"
    ux_or_technical_issue = "ux_or_technical_issue"
    refusal_or_limit = "refusal_or_limit"
    other = "other"


class FrictionSignal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: FrictionCategory = Field(
        description="High-level category describing the type of friction the user experienced."
    )
    detail: str = Field(
        description="Short, PII-free description of the specific friction point observed in the transcript."
    )


class ConversationInsightExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary_intent: str = Field(
        description="Concise phrase summarizing what the user was trying to accomplish in this conversation."
    )
    goal_achieved: bool = Field(
        description="True if the assistant satisfied the user's main request; False otherwise."
    )
    sentiment: UserSentiment = Field(
        description="Overall user sentiment across the conversation, weighted toward the final turns."
    )
    feature_requests: List[str] = Field(
        description=(
            "Explicit or implicit product capabilities, tools, or workflows the user wanted "
            "that are not currently supported. Empty list if none."
        )
    )
    friction_signals: List[FrictionSignal] = Field(
        description=(
            "Specific moments where the user experienced confusion, corrections, misunderstandings, "
            "technical issues, or limitations. Empty list if none."
        )
    )
    summary: str = Field(
        description="One-to-two sentence PII-free summary of the conversation and its main product takeaway."
    )