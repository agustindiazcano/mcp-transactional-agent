"""Read-only transaction listing for the Phase 4 dashboard.

The dashboard (src/ui/) never touches Postgres directly -- it consumes this
endpoint only, per CLAUDE.md Section 5d's API-consumer constraint.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies import get_db_session
from src.api.schemas import TransactionSummary
from src.api.security import require_read_api_key
from src.core.repositories.transaction_repository import get_recent_transactions

# Every row carries a claim's payload and judge trail: reads need the shared key.
router = APIRouter(
    prefix="/api/v1",
    tags=["transactions"],
    dependencies=[Depends(require_read_api_key)],
)

TRANSACTIONS_MAX_LIMIT = 200


@router.get("/transactions", response_model=list[TransactionSummary])
async def list_transactions(
    limit: int = Query(50, ge=1, le=TRANSACTIONS_MAX_LIMIT),
    session: AsyncSession = Depends(get_db_session),  # noqa: B008 -- FastAPI DI idiom
) -> list[TransactionSummary]:
    rows = await get_recent_transactions(session, limit=limit)
    return [TransactionSummary.model_validate(row) for row in rows]
