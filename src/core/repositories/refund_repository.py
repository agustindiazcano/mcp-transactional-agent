"""Database access for the `refunds` ledger.

Pure DB access only -- no HTTP calls here (CLAUDE.md: repositories are for
database access only). Backs the MCP `execute_refund` tool and the per-user
refund history behind `get_refund_history`. `refunds` has no user_id: a
refund's `transaction_id` is the order it refunded, so history by user is a
join through `orders`.
"""
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.models import Order, Refund
from src.core.services.refund_invariant import refund_rejection


@dataclass(frozen=True)
class RefundOutcome:
    """What `refund_within_order` did. `refund` is None only when rejected."""

    status: Literal["executed", "already_executed", "rejected"]
    refund: Refund | None
    reason: str | None = None


async def _refund_for_request(session: AsyncSession, request_id: str) -> Refund | None:
    result = await session.execute(select(Refund).where(Refund.request_id == request_id))
    return result.scalar_one_or_none()


async def refund_within_order(
    session: AsyncSession,
    *,
    request_id: str,
    transaction_id: str,
    amount: float,
    currency: str,
) -> RefundOutcome:
    """Record a refund at most once per `request_id`, and never beyond its order.

    Idempotency first: a `request_id` already on file returns that refund as
    "already_executed", even if the replayed arguments differ, so a retry or a
    sweeper requeue can never change or repeat what was refunded.

    Otherwise, in one transaction with the order row locked (SELECT ... FOR
    UPDATE), the refund must pass `refund_rejection`: an existing order, its
    currency, and room left after earlier refunds. The lock serializes claims
    on the same order, so concurrent claims with different request_ids can't
    each see the full balance (2026-12-18 security audit, F2). The request_id
    is checked again under the lock, for a concurrent call with the same id.
    """
    existing = await _refund_for_request(session, request_id)
    if existing is not None:
        await session.commit()
        return RefundOutcome("already_executed", existing)

    order = (
        await session.execute(
            select(Order).where(Order.order_id == transaction_id).with_for_update()
        )
    ).scalar_one_or_none()

    existing = await _refund_for_request(session, request_id)
    if existing is not None:
        await session.commit()
        return RefundOutcome("already_executed", existing)

    already_refunded = Decimal("0.00")
    if order is not None:
        total = await session.scalar(
            select(func.sum(Refund.amount)).where(Refund.transaction_id == transaction_id)
        )
        already_refunded = Decimal(total) if total is not None else Decimal("0.00")

    reason = refund_rejection(
        order_amount=order.amount if order is not None else None,
        order_currency=order.currency if order is not None else "",
        already_refunded=already_refunded,
        amount=Decimal(str(amount)),
        currency=currency,
    )
    if reason is not None:
        await session.rollback()
        return RefundOutcome("rejected", None, reason)

    stmt = (
        insert(Refund)
        .values(
            request_id=request_id,
            transaction_id=transaction_id,
            amount=Decimal(str(amount)),
            currency=currency,
        )
        .on_conflict_do_nothing(index_elements=[Refund.request_id])
        .returning(Refund.id)
    )
    inserted_id = (await session.execute(stmt)).scalar_one_or_none()
    await session.commit()

    refund = await _refund_for_request(session, request_id)
    if refund is None:  # unreachable: the row was inserted or already existed
        raise RuntimeError(f"Refund for {request_id!r} vanished after its insert")
    return RefundOutcome("executed" if inserted_id is not None else "already_executed", refund)


async def list_refunds_for_user(
    session: AsyncSession, user_id: str, *, limit: int
) -> list[Refund]:
    """Return up to `limit` refunds on `user_id`'s orders, newest first."""
    stmt = (
        select(Refund)
        .join(Order, Order.order_id == Refund.transaction_id)
        .where(Order.user_id == user_id)
        .order_by(Refund.created_at.desc(), Refund.id.desc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def summarize_refunds_for_user(
    session: AsyncSession, user_id: str
) -> tuple[int, dict[str, Decimal]]:
    """Return `(count, totals_by_currency)` over all of `user_id`'s refunds.

    Totals are per currency, never summed across currencies.
    """
    stmt = (
        select(Refund.currency, func.count(Refund.id), func.sum(Refund.amount))
        .join(Order, Order.order_id == Refund.transaction_id)
        .where(Order.user_id == user_id)
        .group_by(Refund.currency)
    )
    rows = (await session.execute(stmt)).all()
    count = sum(int(row[1]) for row in rows)
    totals = {str(row[0]): Decimal(row[2]) for row in rows}
    return count, totals
