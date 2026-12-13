"""A fake ERP for testing. It can give every result that the real ERP can give."""

import asyncio
import random
from collections.abc import Callable
from enum import StrEnum

from app.erp import ErpClient, ErpOrder, ErpReceipt, ErpRejected, ErpTimeout, ErpUnavailable


class Outcome(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    UNAVAILABLE = "unavailable"
    # Both cases give the same ErpTimeout, so the caller cannot tell if the order was created.
    TIMEOUT_ORDER_CREATED = "timeout_order_created"
    TIMEOUT_ORDER_LOST = "timeout_order_lost"


Choose = Callable[[ErpOrder], Outcome]


def always(outcome: Outcome) -> Choose:
    def choose(_: ErpOrder) -> Outcome:
        return outcome

    return choose


ALWAYS_ACCEPT = always(Outcome.ACCEPTED)


def mostly_accept(_: ErpOrder) -> Outcome:
    """Pick a random result. Used when running the service locally."""
    weights = {
        Outcome.ACCEPTED: 70,
        Outcome.UNAVAILABLE: 15,
        Outcome.REJECTED: 5,
        Outcome.TIMEOUT_ORDER_CREATED: 5,
        Outcome.TIMEOUT_ORDER_LOST: 5,
    }
    return random.choices(list(weights), weights=list(weights.values()))[0]  # noqa: S311


class FakeErp(ErpClient):
    """Accepts the same order twice, so tests can see a double send as two items in `orders`."""

    def __init__(self, choose: Choose = ALWAYS_ACCEPT, latency: float = 0) -> None:
        self.choose = choose
        self.latency = latency
        self.calls = 0
        self.orders: list[ErpOrder] = []  # orders that the ERP has created

    async def send_order(self, order: ErpOrder) -> ErpReceipt:
        self.calls += 1
        outcome = self.choose(order)
        await asyncio.sleep(self.latency)
        match outcome:
            case Outcome.UNAVAILABLE:
                raise ErpUnavailable("connection refused")
            case Outcome.REJECTED:
                raise ErpRejected(f"item {order.item_id} is blocked for purchasing")
            case Outcome.TIMEOUT_ORDER_LOST:
                raise ErpTimeout("no response within the deadline")
            case Outcome.TIMEOUT_ORDER_CREATED:
                self.orders.append(order)
                raise ErpTimeout("no response within the deadline")
            case Outcome.ACCEPTED:
                self.orders.append(order)
                return ErpReceipt(erp_reference=f"ERP-{order.order_id[:8]}-{len(self.orders)}")
