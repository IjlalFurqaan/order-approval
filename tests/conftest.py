import os
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import BUSINESS_TIMEZONE
from app.db import Sessions, get_session
from app.main import app
from app.models import Base, OrderProposal, Status, VendorCalendar

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://postgres:postgres@127.0.0.1:55432/orders_test"
)

VENDOR = "V-1"
PLANNER = {"X-User-Id": "anna", "X-User-Role": "planner"}
VIEWER = {"X-User-Id": "vic", "X-User-Role": "viewer"}

MakeProposal = Callable[..., Awaitable[OrderProposal]]


def today() -> date:
    return datetime.now(BUSINESS_TIMEZONE).date()


@pytest.fixture
async def sessions() -> AsyncIterator[Sessions]:
    """Empty tables in a real PostgreSQL. With NullPool, each session has its own connection."""
    if not TEST_DATABASE_URL.endswith("_test"):
        pytest.exit("Refusing to run: the tests drop all tables, so the database must end in _test")
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def client(sessions: Sessions) -> AsyncIterator[AsyncClient]:
    async def override() -> AsyncIterator[AsyncSession]:
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_session] = override
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers=PLANNER
    ) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
async def make_proposal(sessions: Sessions) -> MakeProposal:
    """Creates a proposal for tomorrow. The vendor is open every day for the next 30 days."""
    async with sessions.begin() as session:
        for offset in range(30):
            day = today() + timedelta(days=offset)
            session.add(VendorCalendar(vendor_id=VENDOR, calendar_date=day, is_open=True))

    async def make(**overrides: Any) -> OrderProposal:
        values: dict[str, Any] = {
            "vendor_id": VENDOR,
            "item_id": "ITEM-1",
            "quantity": 10,
            "delivery_date": today() + timedelta(days=1),
        }
        if overrides.get("status", Status.PENDING) is not Status.PENDING:
            now = datetime.now(UTC)
            values |= {"approved_by": "anna", "approved_at": now, "next_attempt_at": now}
        proposal = OrderProposal(**(values | overrides))
        async with sessions.begin() as session:
            session.add(proposal)
        return proposal

    return make
