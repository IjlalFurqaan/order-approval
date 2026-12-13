"""The ERP client interface, as documented in ERP.md."""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class ErpOrder:
    order_id: str  # your identifier for the order
    vendor_id: str
    item_id: str
    quantity: int
    delivery_date: date


@dataclass(frozen=True)
class ErpReceipt:
    erp_reference: str  # the ERP's identifier for the created order


class ErpRejected(Exception):
    """The ERP received the order and refused it. `reason` explains why."""

    reason: str

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ErpUnavailable(Exception):
    """A connection to the ERP could not be established."""


class ErpTimeout(Exception):
    """No response arrived within the client deadline."""


class ErpClient:
    async def send_order(self, order: ErpOrder) -> ErpReceipt:
        """Send one order to the ERP."""
        raise NotImplementedError
