from datetime import datetime
from typing import Annotated, Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from src.core.config import settings
from src.core.currency import Currency
from src.core.field_types import FREE_TEXT_PATTERN, CentAmount, Identifier


class ClaimRequest(BaseModel):
    """A claim submitted to the gateway.

    The refund details are optional -- a free-text claim is still judged --
    but without both `order_id` and `amount` there is nothing to execute, so
    an approved claim lacking them routes to PENDING_HUMAN_REVIEW instead of
    COMPLETED. When present they carry the same limits the MCP boundary
    enforces, so an out-of-bounds refund fails here with a 422 rather than
    after the judges approve it.

    Every string is bounded and restricted (src/core/field_types.py), and unknown
    fields are rejected: everything here reaches a queue, a JSONB column and the
    judges' prompts.
    """

    model_config = ConfigDict(extra="forbid")

    user_id: Identifier
    # Never empty: an empty claim used to skip the Prompt Guard, retrieval and the
    # Front-Desk gate. Surrounding whitespace is trimmed before the length check.
    claim_text: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=settings.CLAIM_TEXT_MAX_LENGTH,
            pattern=FREE_TEXT_PATTERN,
        ),
    ]
    request_id: Identifier = Field(default_factory=lambda: str(uuid4()))
    order_id: Identifier | None = None
    amount: CentAmount | None = Field(default=None, le=settings.REFUND_MAX_AMOUNT)
    currency: Currency | None = None


class TransactionSummary(BaseModel):
    """Read-only view of a transaction row for the Phase 4 dashboard."""

    request_id: str
    status: str
    created_at: datetime
    updated_at: datetime
    payload: dict[str, Any]
    judge_trail: dict[str, Any] | None = None

    model_config = {"from_attributes": True}


class SystemHealth(BaseModel):
    """Aggregate health snapshot for the dashboard's top strip.

    A response at all proves the gateway itself is alive.
    """

    gateway: bool = True
    db: bool
    mcp: bool
