"""The refund invariant `execute_refund` enforces, as a pure rule.

A refund must target an existing order, in the order's currency, and fit in what
the order has left after earlier refunds. The worker's evidence check already
tests this, but seconds before the refund and with no lock, so concurrent claims
on one order (different request_ids) each saw the full balance and each refunded
it (2026-12-18 security audit, F2). The MCP tool now re-applies this rule inside
its own transaction, with the order row locked (refund_repository.py).

Pure: no DB, no I/O, so every outcome is a fixed input/expected pair in tests.
"""
from decimal import Decimal

ORDER_NOT_FOUND = "order_not_found"
CURRENCY_MISMATCH = "currency_mismatch"
EXCEEDS_ORDER = "exceeds_order"


def refund_rejection(
    *,
    order_amount: Decimal | None,
    order_currency: str,
    already_refunded: Decimal,
    amount: Decimal,
    currency: str,
) -> str | None:
    """Return why the refund is refused, or None if it is allowed.

    `order_amount` is None when the order does not exist. `already_refunded`
    sums every earlier refund on the order, whatever its currency: counting a
    stray foreign-currency row only ever refuses more, never less.
    """
    if order_amount is None:
        return ORDER_NOT_FOUND
    if currency != order_currency:
        return CURRENCY_MISMATCH
    if already_refunded + amount > order_amount:
        return EXCEEDS_ORDER
    return None
