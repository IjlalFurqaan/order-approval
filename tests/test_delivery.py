"""Tests the worker with a real PostgreSQL and a fake ERP that accepts the same order twice."""

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from httpx import AsyncClient

from app import worker
from app.db import Sessions
from app.erp import ErpClient, ErpOrder, ErpReceipt
from app.fake_erp import FakeErp, Outcome, always
from app.models import OrderProposal, Status
from app.worker import claim_next, deliver_next, park_stale_sends, record_result, retry_delay, send
from tests.conftest import MakeProposal


async def load(sessions: Sessions, proposal_id: UUID) -> OrderProposal:
    async with sessions() as session:
        return await session.get_one(OrderProposal, proposal_id)


async def make_due(sessions: Sessions, proposal_id: UUID) -> None:
    async with sessions.begin() as session:
        (await session.get_one(OrderProposal, proposal_id)).next_attempt_at = datetime.now(UTC)


async def make_stale(sessions: Sessions, proposal_id: UUID) -> None:
    async with sessions.begin() as session:
        proposal = await session.get_one(OrderProposal, proposal_id)
        proposal.claimed_at = datetime.now(UTC) - worker.STALE_AFTER - timedelta(seconds=1)


async def test_approved_order_reaches_the_erp(
    client: AsyncClient, make_proposal: MakeProposal, sessions: Sessions
) -> None:
    proposal = await make_proposal()
    erp = FakeErp()
    assert await deliver_next(sessions, erp) is False  # pending orders are never sent

    await client.post(f"/proposals/{proposal.id}/approve")
    assert await deliver_next(sessions, erp) is True
    assert await deliver_next(sessions, erp) is False

    assert erp.orders == [
        ErpOrder(str(proposal.id), "V-1", "ITEM-1", 10, proposal.delivery_date),
    ]
    stored = await load(sessions, proposal.id)
    assert stored.status is Status.SENT
    assert stored.erp_reference is not None


async def test_concurrent_workers_send_each_order_once(
    make_proposal: MakeProposal, sessions: Sessions
) -> None:
    ids = [(await make_proposal(status=Status.APPROVED)).id for _ in range(40)]
    erp = FakeErp(latency=0.01)

    async def drain() -> None:
        # A worker may stop early if the other workers have locked the last orders. That is fine,
        # as long as all orders are sent in the end.
        while await deliver_next(sessions, erp):
            pass

    await asyncio.gather(*(drain() for _ in range(10)))

    assert Counter(order.order_id for order in erp.orders) == Counter(str(i) for i in ids)
    assert {(await load(sessions, i)).status for i in ids} == {Status.SENT}


async def test_unavailable_is_retried_with_backoff_until_it_succeeds(
    make_proposal: MakeProposal, sessions: Sessions
) -> None:
    proposal = await make_proposal(status=Status.APPROVED)
    erp = FakeErp(always(Outcome.UNAVAILABLE))

    await deliver_next(sessions, erp)
    stored = await load(sessions, proposal.id)
    assert stored.status is Status.APPROVED
    assert stored.last_error is not None
    assert stored.next_attempt_at is not None
    assert stored.next_attempt_at > datetime.now(UTC) + worker.FIRST_RETRY / 2
    assert await deliver_next(sessions, erp) is False  # too early to retry

    await make_due(sessions, proposal.id)
    erp.choose = always(Outcome.ACCEPTED)
    await deliver_next(sessions, erp)

    stored = await load(sessions, proposal.id)
    assert (stored.status, stored.attempts, stored.last_error) == (Status.SENT, 2, None)
    assert len(erp.orders) == 1


def test_retry_delay_grows_and_is_capped() -> None:
    assert [retry_delay(n).total_seconds() for n in (1, 2, 3)] == [5, 10, 20]
    assert retry_delay(10_000) == worker.MAX_RETRY


async def test_rejection_is_final_and_keeps_the_reason(
    make_proposal: MakeProposal, sessions: Sessions
) -> None:
    proposal = await make_proposal(status=Status.APPROVED)
    erp = FakeErp(always(Outcome.REJECTED))

    await deliver_next(sessions, erp)
    await make_due(sessions, proposal.id)
    assert await deliver_next(sessions, erp) is False

    stored = await load(sessions, proposal.id)
    assert stored.status is Status.ERP_REJECTED
    assert stored.last_error == "item ITEM-1 is blocked for purchasing"


@pytest.mark.parametrize("outcome", [Outcome.TIMEOUT_ORDER_CREATED, Outcome.TIMEOUT_ORDER_LOST])
async def test_timeout_is_never_retried_automatically(
    make_proposal: MakeProposal, sessions: Sessions, outcome: Outcome
) -> None:
    proposal = await make_proposal(status=Status.APPROVED)
    erp = FakeErp(always(outcome))

    await deliver_next(sessions, erp)
    await make_due(sessions, proposal.id)
    assert await deliver_next(sessions, erp) is False

    assert erp.calls == 1
    assert (await load(sessions, proposal.id)).status is Status.DELIVERY_UNKNOWN


async def test_lost_order_is_sent_after_a_planner_confirms_it_is_missing(
    client: AsyncClient, make_proposal: MakeProposal, sessions: Sessions
) -> None:
    proposal = await make_proposal(status=Status.APPROVED)
    erp = FakeErp(always(Outcome.TIMEOUT_ORDER_LOST))
    await deliver_next(sessions, erp)

    await client.post(f"/proposals/{proposal.id}/resolve-delivery", json={"found_in_erp": False})
    erp.choose = always(Outcome.ACCEPTED)
    await deliver_next(sessions, erp)

    assert len(erp.orders) == 1
    assert (await load(sessions, proposal.id)).status is Status.SENT


class BrokenErp(ErpClient):
    async def send_order(self, order: ErpOrder) -> ErpReceipt:
        raise ConnectionResetError("connection reset by peer")


class HangingErp(ErpClient):
    async def send_order(self, order: ErpOrder) -> ErpReceipt:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")


@pytest.mark.parametrize("erp", [BrokenErp(), HangingErp()])
async def test_undocumented_failures_are_treated_as_unknown(
    make_proposal: MakeProposal,
    sessions: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    erp: ErpClient,
) -> None:
    monkeypatch.setattr(worker, "SEND_TIMEOUT", 0.05)
    proposal = await make_proposal(status=Status.APPROVED)

    await deliver_next(sessions, erp)

    assert (await load(sessions, proposal.id)).status is Status.DELIVERY_UNKNOWN


async def test_worker_crash_after_sending_does_not_cause_a_second_send(
    make_proposal: MakeProposal, sessions: Sessions
) -> None:
    proposal = await make_proposal(status=Status.APPROVED)
    erp = FakeErp()
    claim = await claim_next(sessions)
    assert claim is not None
    await send(erp, claim.order)  # then the worker crashes before saving the result

    assert await deliver_next(sessions, erp) is False
    await park_stale_sends(sessions)
    assert (await load(sessions, proposal.id)).status is Status.SENDING  # it may still be running

    await make_stale(sessions, proposal.id)
    await park_stale_sends(sessions)
    assert await deliver_next(sessions, erp) is False
    assert (await load(sessions, proposal.id)).status is Status.DELIVERY_UNKNOWN
    assert len(erp.orders) == 1


async def test_slow_worker_can_still_record_its_receipt_after_being_parked(
    make_proposal: MakeProposal, sessions: Sessions
) -> None:
    proposal = await make_proposal(status=Status.APPROVED)
    claim = await claim_next(sessions)
    assert claim is not None
    await make_stale(sessions, proposal.id)
    await park_stale_sends(sessions)

    await record_result(sessions, claim, ErpReceipt("ERP-LATE"))

    stored = await load(sessions, proposal.id)
    assert (stored.status, stored.erp_reference) == (Status.SENT, "ERP-LATE")


async def test_late_result_cannot_overwrite_a_newer_attempt(
    client: AsyncClient, make_proposal: MakeProposal, sessions: Sessions
) -> None:
    proposal = await make_proposal(status=Status.APPROVED)
    old_claim = await claim_next(sessions)
    assert old_claim is not None
    await make_stale(sessions, proposal.id)
    await park_stale_sends(sessions)
    await client.post(f"/proposals/{proposal.id}/resolve-delivery", json={"found_in_erp": False})
    assert await claim_next(sessions) is not None

    await record_result(sessions, old_claim, ErpReceipt("ERP-OLD"))

    stored = await load(sessions, proposal.id)
    assert (stored.status, stored.attempts) == (Status.SENDING, 2)


async def test_run_delivers_the_queue_and_finishes_the_current_send_on_stop(
    make_proposal: MakeProposal, sessions: Sessions
) -> None:
    proposal = await make_proposal(status=Status.APPROVED)
    erp, stop = FakeErp(latency=0.3), asyncio.Event()

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(worker.run(sessions, erp, stop))
        while erp.calls == 0:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        stop.set()  # the order is being sent right now

    assert (await load(sessions, proposal.id)).status is Status.SENT
