"""Pydantic schema for triage output.

``TriageResult`` is the validation gate between model output and the rest of
the system: unknown enum values, ``confidence`` outside [0, 1], missing
fields, wrong types, or a ``summary``/``suggested_action`` over 400 characters
raise a validation error, which ``triage.triage_message`` turns into a
fail-safe fallback result.
"""
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, field_validator


class Category(str, Enum):
    """Allowed values for ``TriageResult.category``."""

    billing = "billing"
    technical = "technical"
    complaint = "complaint"
    question = "question"
    abuse = "abuse"
    spam = "spam"
    other = "other"


class Priority(str, Enum):
    """Allowed values for ``TriageResult.priority`` (P0 most urgent)."""

    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class Message(BaseModel):
    """One input message (id + free text)."""

    id: str
    text: str


class TriageResult(BaseModel):
    """Final triage decision for one message.

    The first seven fields are the model's judgement (after guardrail
    overrides). The diagnostic fields are filled in by code, not the model.
    """

    id: str
    category: Category
    priority: Priority
    summary: str = Field(max_length=400)
    suggested_action: str = Field(max_length=400)
    needs_human: bool
    confidence: float = Field(ge=0.0, le=1.0)

    # diagnostics, not part of the model's judgement but useful for the UI/eval
    flags: list[str] = Field(default_factory=list)
    latency_ms: Optional[float] = None
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    error: Optional[str] = None

    @field_validator("summary", "suggested_action")
    @classmethod
    def not_empty(cls, v: str) -> str:
        """Strip whitespace; replace an empty string with ``"unknown"``."""
        return v.strip() or "unknown"
