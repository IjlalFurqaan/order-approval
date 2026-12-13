"""Sends approved orders to the ERP.

Each delivery has three steps:
1. Save the status `sending`.
2. Call the ERP.
3. Save the result.

Because of step 1, the database always shows that an order may have been sent, even if the worker
crashes. If we are not sure that the ERP has the order, the status becomes `delivery_unknown` and a
person must check. We do not send it again automatically, because the ERP might create it twice.

Several workers can run at the same time.
"""

import asyncio
import logging
import signal
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update

from app.db import Sessions, engine, sessions
from app.erp import ErpClient, ErpOrder, ErpReceipt, ErpRejected, ErpTimeout, ErpUnavailable
from app.fake_erp import FakeErp, mostly_accept
from app.models import OrderProposal, Status

log = logging.getLogger("worker")

CONCURRENT_SENDS = 4
IDLE_SLEEP = 1.0  # seconds to wait when there is nothing to send
SEND_TIMEOUT = 30.0  # seconds to wait for the ERP before we stop waiting
# If an order is `sending` for this long, we assume the worker crashed. This must be much longer
# than SEND_TIMEOUT.
STALE_AFTER = timedelta(minutes=2)
FIRST_RETRY = timedelta(seconds=5)
MAX_RETRY = timedelta(minutes=5)


@dataclass(frozen=True)
class Claim:
    proposal_id: UUID
    attempt: int
    order: ErpOrder


def retry_delay(attempt: int) -> timedelta:
    return min(FIRST_RETRY * 2 ** min(attempt - 1, 10), MAX_RETRY)


async def claim_next(sessions: Sessions) -> Claim | None:
    """Take the next order. SKIP LOCKED means two workers never take the same one."""
    async with sessions.begin() as session:
        now = datetime.now(UTC)
        proposal = await session.scalar(
            select(OrderProposal)
            .where(OrderProposal.status == Status.APPROVED, OrderProposal.next_attempt_at <= now)
            .order_by(OrderProposal.next_attempt_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if proposal is None:
            return None
        proposal.status = Status.SENDING
        proposal.attempts += 1
        proposal.claimed_at = now
        return Claim(
            proposal_id=proposal.id,
            attempt=proposal.attempts,
            order=ErpOrder(
                order_id=str(proposal.id),  # the same ID on every attempt
                vendor_id=proposal.vendor_id,
                item_id=proposal.item_id,
                quantity=proposal.quantity,
                delivery_date=proposal.delivery_date,
            ),
        )


async def send(erp: ErpClient, order: ErpOrder) -> ErpReceipt | Exception:
    try:
        async with asyncio.timeout(SEND_TIMEOUT):
            return await erp.send_order(order)
    except Exception as error:
        return error


async def record_result(sessions: Sessions, claim: Claim, result: ErpReceipt | Exception) -> None:
    async with sessions.begin() as session:
        # A slow worker may finish after its order was marked `delivery_unknown`. Its result is
        # still correct, so we accept it. We check `attempts` to ignore results from an old attempt.
        proposal = await session.scalar(
            select(OrderProposal)
            .where(
                OrderProposal.id == claim.proposal_id,
                OrderProposal.attempts == claim.attempt,
                OrderProposal.status.in_([Status.SENDING, Status.DELIVERY_UNKNOWN]),
            )
            .with_for_update()
        )
        if proposal is None:
            log.error("order %s: late result ignored: %r", claim.proposal_id, result)
            return

        match result:
            case ErpReceipt():
                proposal.status = Status.SENT
                proposal.erp_reference = result.erp_reference
                proposal.last_error = None
            case ErpRejected():
                proposal.status = Status.ERP_REJECTED
                proposal.last_error = result.reason
            case ErpUnavailable():
                # We never connected, so the order did not arrive. It is safe to try again.
                proposal.status = Status.APPROVED
                proposal.next_attempt_at = datetime.now(UTC) + retry_delay(claim.attempt)
                proposal.last_error = f"ERP unavailable: {result}"
            case ErpTimeout() | TimeoutError():
                proposal.status = Status.DELIVERY_UNKNOWN
                proposal.last_error = "ERP did not respond in time; the order may have been created"
            case _:
                # Any other error: we do not know if the order arrived.
                proposal.status = Status.DELIVERY_UNKNOWN
                proposal.last_error = f"Unexpected error: {result!r}"
        log.info(
            "order %s: attempt %d -> %s", claim.proposal_id, claim.attempt, proposal.status.value
        )


async def deliver_next(sessions: Sessions, erp: ErpClient) -> bool:
    """Send one order. Returns False if there was nothing to send."""
    claim = await claim_next(sessions)
    if claim is None:
        return False
    result = await send(erp, claim.order)
    await record_result(sessions, claim, result)
    return True


async def park_stale_sends(sessions: Sessions) -> None:
    """Find orders whose worker crashed while sending, and mark them for a person to check."""
    async with sessions.begin() as session:
        parked = await session.scalars(
            update(OrderProposal)
            .where(
                OrderProposal.status == Status.SENDING,
                OrderProposal.claimed_at < datetime.now(UTC) - STALE_AFTER,
            )
            .values(
                status=Status.DELIVERY_UNKNOWN,
                last_error="Worker stopped during the send; the order may have been created",
            )
            .returning(OrderProposal.id)
        )
        for proposal_id in parked:
            log.warning("order %s: stale send -> delivery_unknown", proposal_id)


async def run(sessions: Sessions, erp: ErpClient, stop: asyncio.Event) -> None:
    async def deliver_loop() -> None:
        while not stop.is_set():
            try:
                worked = await deliver_next(sessions, erp)
            except Exception:  # for example, the database is down
                log.exception("delivery failed")
                worked = False
            if not worked:
                await _sleep_unless_stopped(stop, IDLE_SLEEP)

    async def park_loop() -> None:
        while not stop.is_set():
            try:
                await park_stale_sends(sessions)
            except Exception:
                log.exception("parking stale sends failed")
            await _sleep_unless_stopped(stop, 10)

    async with asyncio.TaskGroup() as tasks:
        for _ in range(CONCURRENT_SENDS):
            tasks.create_task(deliver_loop())
        tasks.create_task(park_loop())


async def _sleep_unless_stopped(stop: asyncio.Event, seconds: float) -> None:
    try:
        async with asyncio.timeout(seconds):
            await stop.wait()
    except TimeoutError:
        pass


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)  # finish current sends, then stop
    log.info("worker started (fake ERP)")
    await run(sessions, FakeErp(mostly_accept, latency=0.3), stop)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
