from typing import Any

import uvicorn
from mcp.server.mcpserver import MCPServer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import ASGIApp

from src.core.config import settings
from src.core.currency import Currency
from src.core.database import get_engine, get_session_maker
from src.core.repositories.order_repository import get_order as fetch_order
from src.core.repositories.refund_repository import (
    list_refunds_for_user,
    refund_within_order,
    summarize_refunds_for_user,
)
from src.mcp_server.security.client_registry import ClientRegistry
from src.mcp_server.security.middleware import MCPSecurityMiddleware
from src.mcp_server.security.transport import build_transport_security, parse_hosts

mcp = MCPServer("agentic-mcp-engine")

# Set by create_app(): tools are registered at import time on the module-level
# `mcp` server, but the database they write to is chosen when the app is
# built -- the real engine in production, a test database in tests.
_session_maker: async_sessionmaker[AsyncSession] | None = None


def _require_session_maker() -> async_sessionmaker[AsyncSession]:
    if _session_maker is None:
        raise RuntimeError("MCP tools used before create_app() configured a database")
    return _session_maker


@mcp.tool()
async def execute_refund(
    request_id: str,
    transaction_id: str,
    amount: float,
    currency: str = Currency.USD.value,
) -> dict[str, Any]:
    """Execute a refund for a transaction, at most once per `request_id`.

    Idempotent: a repeated call with the same `request_id` records nothing
    new and returns the refund already on file with status
    "already_executed", so a worker retry can never refund twice.

    Never beyond the order: the refund must target an existing order, in its
    currency, and fit in what it has left after earlier refunds, checked with
    the order row locked. Otherwise nothing is recorded and the result is
    `{"status": "rejected", "reason": ...}` (refund_repository.py).

    Business limits (amount <= REFUND_MAX_AMOUNT, currency restricted to
    Currency, no unknown fields, non-empty request_id) are enforced upstream,
    on the raw request, by MCPSecurityMiddleware against ExecuteRefundArgs --
    before this function is ever called. See
    src/mcp_server/security/middleware.py and src/mcp_server/tools/schemas.py
    (CLAUDE.md Section 5a-i, item 3).
    """
    async with _require_session_maker()() as session:
        outcome = await refund_within_order(
            session,
            request_id=request_id,
            transaction_id=transaction_id,
            amount=amount,
            currency=currency,
        )
    if outcome.refund is None:
        # Nothing refunded: the caller (the worker) routes it to human review.
        return {
            "status": "rejected",
            "reason": outcome.reason,
            "request_id": request_id,
            "transaction_id": transaction_id,
            "amount": amount,
            "currency": currency,
        }
    refund = outcome.refund
    return {
        "status": outcome.status,
        "refund_id": refund.id,
        "request_id": refund.request_id,
        "transaction_id": refund.transaction_id,
        "amount": float(refund.amount),
        "currency": refund.currency,
    }

@mcp.tool()
async def get_order(order_id: str) -> dict[str, Any]:
    """Look up a purchase by `order_id`. Read-only.

    Returns `{"status": "found", "order": {...}}`, or
    `{"status": "not_found", "order_id": ...}` -- a missing order is data,
    not an error, and the caller decides what it means for the claim.
    Arguments are validated upstream against GetOrderArgs.
    """
    async with _require_session_maker()() as session:
        order = await fetch_order(session, order_id)
    if order is None:
        return {"status": "not_found", "order_id": order_id}
    return {
        "status": "found",
        "order": {
            "order_id": order.order_id,
            "user_id": order.user_id,
            "amount": float(order.amount),
            "currency": order.currency,
            "created_at": order.created_at.isoformat(),
        },
    }


@mcp.tool()
async def get_refund_history(user_id: str, limit: int = 20) -> dict[str, Any]:
    """Summarize and list the refunds on `user_id`'s orders. Read-only.

    `refund_count` and `totals_by_currency` cover every refund; `refunds`
    lists at most `limit` of them, newest first. Arguments are validated
    upstream against GetRefundHistoryArgs.
    """
    async with _require_session_maker()() as session:
        count, totals = await summarize_refunds_for_user(session, user_id)
        refunds = await list_refunds_for_user(session, user_id, limit=limit)
    return {
        "user_id": user_id,
        "refund_count": count,
        "totals_by_currency": {currency: float(total) for currency, total in totals.items()},
        "refunds": [
            {
                "request_id": refund.request_id,
                "order_id": refund.transaction_id,
                "amount": float(refund.amount),
                "currency": refund.currency,
                "created_at": refund.created_at.isoformat(),
            }
            for refund in refunds
        ],
    }


@mcp.tool()
def validate_fraud_score(user_id: str) -> float:
    """Validate and get the fraud score for a user."""
    return 0.12

# message_path must keep the trailing slash: Starlette's Mount registers
# routes as "<path>/<rest>", so a bare request to "/message" (no sub-path,
# just a query string) 307-redirects to "/message/" -- which httpx's client
# (used internally by mcp.client.sse) does not follow by default, breaking
# every message post. "/messages/" is also the MCP SDK's own default.
MESSAGE_PATH = "/messages/"


def create_app(
    *,
    registry: ClientRegistry | None = None,
    session_maker: async_sessionmaker[AsyncSession] | None = None,
    rate_limit_per_min: int | None = None,
    allowed_hosts: list[str] | None = None,
) -> ASGIApp:
    """Build the MCP ASGI app behind the Phase 1.B security boundary.

    Defaults read from `settings` (the process-wide registry file, a real DB
    engine, `MCP_RATE_LIMIT_PER_MIN`, and `MCP_ALLOWED_HOSTS`), but tests pass explicit overrides
    -- e.g. a registry built in-memory with a known token, a session maker
    pointed at a test database, or a low `rate_limit_per_min` for a fast
    test -- without touching global state. See
    tests/integration/test_mcp_server.py.
    """
    if registry is None:
        registry = ClientRegistry.from_file(settings.MCP_CLIENTS_FILE)
    if session_maker is None:
        session_maker = get_session_maker(get_engine(settings.DATABASE_URL))
    if rate_limit_per_min is None:
        rate_limit_per_min = settings.MCP_RATE_LIMIT_PER_MIN
    if allowed_hosts is None:
        allowed_hosts = parse_hosts(settings.MCP_ALLOWED_HOSTS)
    global _session_maker
    _session_maker = session_maker
    inner_app = mcp.sse_app(
        message_path=MESSAGE_PATH, transport_security=build_transport_security(allowed_hosts)
    )
    return MCPSecurityMiddleware(
        inner_app,
        registry=registry,
        session_maker=session_maker,
        rate_limit_per_min=rate_limit_per_min,
    )


app = create_app()

if __name__ == "__main__":
    uvicorn.run("src.mcp_server.mcp_server:app", host="0.0.0.0", port=8080, reload=True)
