"""Unit tests for the gateway's read-API key (src/api/security.py) and the
bounded `limit` on GET /api/v1/transactions.

Interim control from the 2026-12-18 security audit (F1): the transaction list
returned every claim's payload and judge trail to anyone, with no cap on
`limit`. Until the gateway has a login, reads need a shared key the dashboard
holds. With no key configured the endpoint fails closed.
"""
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from src.api.dependencies import get_db_session
from src.api.main import app
from src.core.config import settings

KEY = "test-read-key-0123456789abcdef"


async def _no_db() -> AsyncGenerator[Any, None]:
    yield AsyncMock()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(settings, "GATEWAY_READ_API_KEY", KEY)
    app.dependency_overrides[get_db_session] = _no_db
    yield TestClient(app)  # no `with`: the lifespan (DB, broker) never starts
    app.dependency_overrides.clear()


@pytest.fixture
def no_rows():
    with patch(
        "src.api.routers.transactions.get_recent_transactions",
        new_callable=AsyncMock,
        return_value=[],
    ) as mock:
        yield mock


def test_transactions_without_a_key_is_401(client: TestClient, no_rows: AsyncMock) -> None:
    response = client.get("/api/v1/transactions")

    assert response.status_code == 401
    no_rows.assert_not_awaited()


def test_transactions_with_a_wrong_key_is_401(client: TestClient, no_rows: AsyncMock) -> None:
    response = client.get("/api/v1/transactions", headers={"X-API-Key": KEY + "x"})

    assert response.status_code == 401
    no_rows.assert_not_awaited()


def test_transactions_with_the_key_is_200(client: TestClient, no_rows: AsyncMock) -> None:
    response = client.get("/api/v1/transactions", headers={"X-API-Key": KEY})

    assert response.status_code == 200
    no_rows.assert_awaited_once()


def test_transactions_fail_closed_when_no_key_is_configured(
    client: TestClient, no_rows: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "GATEWAY_READ_API_KEY", "")

    for headers in ({}, {"X-API-Key": ""}):
        response = client.get("/api/v1/transactions", headers=headers)
        assert response.status_code == 503
    no_rows.assert_not_awaited()


@pytest.mark.parametrize("limit", [0, -1, 201, 10**9])
def test_transactions_limit_is_bounded(
    client: TestClient, no_rows: AsyncMock, limit: int
) -> None:
    response = client.get(
        "/api/v1/transactions", params={"limit": limit}, headers={"X-API-Key": KEY}
    )

    assert response.status_code == 422
    no_rows.assert_not_awaited()


def test_transactions_limit_at_the_cap_is_accepted(client: TestClient, no_rows: AsyncMock) -> None:
    response = client.get(
        "/api/v1/transactions", params={"limit": 200}, headers={"X-API-Key": KEY}
    )

    assert response.status_code == 200
    assert no_rows.await_args.kwargs["limit"] == 200
