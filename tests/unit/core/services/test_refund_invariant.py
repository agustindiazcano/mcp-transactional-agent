"""Unit tests for the refund invariant (src/core/services/refund_invariant.py).

The rule `execute_refund` enforces inside its own locked transaction
(2026-12-18 security audit, F2): the worker's evidence check ran seconds before
the refund, with no lock, so concurrent claims on one order (different
request_ids) each saw the full balance and each refunded it.
"""
from decimal import Decimal

import pytest

from src.core.services.refund_invariant import (
    CURRENCY_MISMATCH,
    EXCEEDS_ORDER,
    ORDER_NOT_FOUND,
    refund_rejection,
)


def _reject(
    *,
    order_amount: str | None = "100.00",
    order_currency: str = "USD",
    already_refunded: str = "0.00",
    amount: str = "40.00",
    currency: str = "USD",
) -> str | None:
    return refund_rejection(
        order_amount=None if order_amount is None else Decimal(order_amount),
        order_currency=order_currency,
        already_refunded=Decimal(already_refunded),
        amount=Decimal(amount),
        currency=currency,
    )


def test_a_refund_within_the_order_is_allowed() -> None:
    assert _reject() is None


def test_refunding_exactly_what_remains_is_allowed() -> None:
    assert _reject(already_refunded="60.00", amount="40.00") is None


def test_a_refund_on_an_unknown_order_is_rejected() -> None:
    assert _reject(order_amount=None) == ORDER_NOT_FOUND


def test_a_refund_in_another_currency_is_rejected() -> None:
    assert _reject(currency="EUR") == CURRENCY_MISMATCH


@pytest.mark.parametrize(
    ("already_refunded", "amount"),
    [("0.00", "100.01"), ("60.00", "40.01"), ("100.00", "0.01")],
)
def test_a_refund_beyond_what_remains_is_rejected(already_refunded: str, amount: str) -> None:
    assert _reject(already_refunded=already_refunded, amount=amount) == EXCEEDS_ORDER


def test_an_over_refunded_order_rejects_any_further_refund() -> None:
    """Rows written before this check existed can already exceed the order."""
    assert _reject(already_refunded="182.00", amount="1.00") == EXCEEDS_ORDER
