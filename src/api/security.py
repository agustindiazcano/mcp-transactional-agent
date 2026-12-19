"""Interim access control for the gateway's read API.

GET /api/v1/transactions returns every claim's payload (user_id, order_id,
amount, claim text) and judge trail, which made it a map of who owns which order
(2026-12-18 security audit, F1). Until the gateway has a login, reads require a
shared key the dashboard holds, sent as X-API-Key and compared in constant time.
With no key configured the endpoint fails closed.
"""
import hmac

from fastapi import Header, HTTPException, status

from src.core.config import settings


async def require_read_api_key(x_api_key: str = Header(default="")) -> None:
    """Reject the request unless it carries the configured read-API key."""
    expected = settings.GATEWAY_READ_API_KEY
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Read API is not configured",
        )
    if not hmac.compare_digest(x_api_key.encode(), expected.encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")
