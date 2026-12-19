"""Integration tests for src.core.repositories.refund_repository.

`request_id` is the refund's idempotency key: a retried `execute_refund`
call (worker retry, redelivered message, Recovery Sweeper requeue) must
return the refund that already exists instead of recording a second one.

The order invariant (2026-12-18 security audit, F2): a refund must target an
existing order, in its currency, and fit in what the order has left. It is
checked with the order row locked, so concurrent claims on one order with
different request_ids can never refund more than the order.

Needs a real PostgreSQL: the guarantees come from the UNIQUE constraint,
ON CONFLICT and SELECT ... FOR UPDATE, not from application code.
"""
import asyncio
from collections.abc import AsyncGenerator
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from src.core.config import settings
from src.core.database import get_engine, get_session_maker
from src.core.models import Refund
from src.core.repositories.order_repository import insert_orders_if_absent
from src.core.repositories.refund_repository import RefundOutcome, refund_within_order
from src.core.services.refund_invariant import (
    CURRENCY_MISMATCH,
    EXCEEDS_ORDER,
    ORDER_NOT_FOUND,
)

ORDERS = [
    {"order_id": "ord-1", "user_id": "u1", "amount": 100.0, "currency": "USD"},
    {"order_id": "ord-2", "user_id": "u1", "amount": 50.0, "currency": "EUR"},
]


@pytest_asyncio.fixture
async def db_engine() -> AsyncGenerator[AsyncEngine, None]:
    engine = get_engine(settings.DATABASE_URL)
    async with get_session_maker(engine)() as session:
        await insert_orders_if_absent(session, ORDERS)
    yield engine
    # Never Base.metadata.drop_all() -- see test_worker.py. Only clear this
    # file's own rows.
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE TABLE refunds, orders RESTART IDENTITY CASCADE"))
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncGenerator[AsyncSession, None]:
    async with get_session_maker(db_engine)() as session:
        yield session


async def _refund(
    session: AsyncSession, request_id: str, order_id: str, amount: float, currency: str = "USD"
) -> RefundOutcome:
    return await refund_within_order(
        session, request_id=request_id, transaction_id=order_id, amount=amount, currency=currency
    )


@pytest.mark.asyncio
async def test_first_call_records_refund(db_session: AsyncSession) -> None:
    outcome = await _refund(db_session, "req-repo-1", "ord-1", 50.25)

    assert outcome.status == "executed"
    assert outcome.refund is not None
    assert outcome.refund.request_id == "req-repo-1"
    assert outcome.refund.transaction_id == "ord-1"
    assert outcome.refund.amount == Decimal("50.25")
    assert outcome.refund.currency == "USD"


@pytest.mark.asyncio
async def test_repeated_request_id_returns_existing_refund(db_session: AsyncSession) -> None:
    first = await _refund(db_session, "req-repo-2", "ord-2", 10.0, "EUR")
    second = await _refund(db_session, "req-repo-2", "ord-2", 10.0, "EUR")

    assert second.status == "already_executed"
    assert first.refund is not None and second.refund is not None
    assert second.refund.id == first.refund.id
    count = await db_session.scalar(
        select(func.count()).select_from(Refund).where(Refund.request_id == "req-repo-2")
    )
    assert count == 1


@pytest.mark.asyncio
async def test_replay_with_different_args_returns_the_original_refund(
    db_session: AsyncSession,
) -> None:
    """A replay can never change what was refunded: the stored row wins."""
    await _refund(db_session, "req-repo-3", "ord-1", 10.0)
    replay = await _refund(db_session, "req-repo-3", "ord-1", 9999.0)

    assert replay.status == "already_executed"
    assert replay.refund is not None and replay.refund.amount == Decimal("10.00")


@pytest.mark.asyncio
async def test_a_replay_of_the_last_refund_on_a_full_order_is_already_executed(
    db_session: AsyncSession,
) -> None:
    """Idempotency wins over the balance check: a sweeper requeue of the refund
    that used up the order must read already_executed, not exceeds_order."""
    await _refund(db_session, "req-full", "ord-1", 100.0)

    replay = await _refund(db_session, "req-full", "ord-1", 100.0)

    assert replay.status == "already_executed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("order_id", "amount", "currency", "reason"),
    [
        ("ord-missing", 10.0, "USD", ORDER_NOT_FOUND),
        ("ord-1", 10.0, "EUR", CURRENCY_MISMATCH),
        ("ord-1", 100.01, "USD", EXCEEDS_ORDER),
    ],
)
async def test_a_refund_breaking_the_order_invariant_is_rejected_and_not_recorded(
    db_session: AsyncSession, order_id: str, amount: float, currency: str, reason: str
) -> None:
    outcome = await _refund(db_session, "req-bad", order_id, amount, currency)

    assert outcome.status == "rejected"
    assert outcome.reason == reason
    assert outcome.refund is None
    assert await db_session.scalar(select(func.count()).select_from(Refund)) == 0


@pytest.mark.asyncio
async def test_earlier_refunds_count_against_the_order(db_session: AsyncSession) -> None:
    assert (await _refund(db_session, "req-a", "ord-1", 60.0)).status == "executed"
    assert (await _refund(db_session, "req-b", "ord-1", 40.0)).status == "executed"

    third = await _refund(db_session, "req-c", "ord-1", 0.01)

    assert third.status == "rejected"
    assert third.reason == EXCEEDS_ORDER


@pytest.mark.asyncio
async def test_concurrent_claims_on_one_order_never_refund_more_than_the_order(
    db_engine: AsyncEngine,
) -> None:
    """The TOCTOU the audit found: 10 claims, each for the whole order, at once."""
    session_maker = get_session_maker(db_engine)

    async def one(i: int) -> RefundOutcome:
        async with session_maker() as session:
            return await _refund(session, f"req-race-{i}", "ord-1", 100.0)

    outcomes = await asyncio.gather(*(one(i) for i in range(10)))

    assert sorted(o.status for o in outcomes).count("executed") == 1
    assert all(o.reason == EXCEEDS_ORDER for o in outcomes if o.status == "rejected")
    async with session_maker() as session:
        total = await session.scalar(
            select(func.sum(Refund.amount)).where(Refund.transaction_id == "ord-1")
        )
    assert total == Decimal("100.00")


@pytest.mark.asyncio
async def test_concurrent_partial_refunds_stop_at_the_order_total(db_engine: AsyncEngine) -> None:
    session_maker = get_session_maker(db_engine)

    async def one(i: int) -> RefundOutcome:
        async with session_maker() as session:
            return await _refund(session, f"req-part-{i}", "ord-1", 30.0)

    outcomes = await asyncio.gather(*(one(i) for i in range(6)))

    assert [o.status for o in outcomes].count("executed") == 3  # 3 x 30 <= 100 < 4 x 30


@pytest.mark.asyncio
async def test_concurrent_calls_with_one_request_id_record_one_refund(
    db_engine: AsyncEngine,
) -> None:
    session_maker = get_session_maker(db_engine)

    async def one() -> RefundOutcome:
        async with session_maker() as session:
            return await _refund(session, "req-same", "ord-1", 80.0)

    outcomes = await asyncio.gather(*(one() for _ in range(5)))

    assert sorted(o.status for o in outcomes) == ["already_executed"] * 4 + ["executed"]
