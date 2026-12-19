"""Field types shared by the gateway's ingestion schema and the MCP boundary.

Shared like `currency.py`, so a claim the gateway accepts can never carry an
identifier or amount the refund tool rejects, and the boundary enforces the same
limits again regardless of what reached it (CLAUDE.md Section 5a-i, item 3).

Found by the 2026-12-18 security audit: identifiers were unbounded free text, so
a multi-MB user_id went into three judge prompts, a NUL byte made the worker drop
a claim the gateway had already answered 202, and a request_id could carry an
instruction into the judges' reference block. An amount under a cent was rounded
to a 0.00 refund that still ended COMPLETED.
"""

from decimal import Decimal
from math import isfinite
from typing import Annotated

from pydantic import AfterValidator, StringConstraints

IDENTIFIER_MAX_LENGTH = 64

# Letters, digits and the separators the ids in use need (uuid4, "ord-1001",
# "user-1", an email as user id). No whitespace, quotes, brackets, backslashes or
# control characters, so an id can't carry Markdown, a tag or an instruction.
Identifier = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=IDENTIFIER_MAX_LENGTH,
        pattern=r"^[A-Za-z0-9._@:+-]+$",
    ),
]


def _whole_cents(amount: float) -> float:
    """Reject non-finite, non-positive and sub-cent amounts."""
    if not isfinite(amount) or amount <= 0:
        raise ValueError("amount must be a positive, finite number")
    exponent = Decimal(str(amount)).as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise ValueError("amount must be in whole cents (at most 2 decimal places)")
    return amount


CentAmount = Annotated[float, AfterValidator(_whole_cents)]

# Printable text plus newline, carriage return and tab. NUL and the other control
# characters (ANSI escapes included) are rejected: Postgres refuses NUL in JSONB,
# and escapes forge log lines.
FREE_TEXT_PATTERN = r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f]*$"
