# ERP client interface

Copied from the assignment appendix. Implemented in [`app/erp.py`](app/erp.py); the fake is in
[`app/fake_erp.py`](app/fake_erp.py).

```python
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


class ErpUnavailable(Exception):
    """A connection to the ERP could not be established."""


class ErpTimeout(Exception):
    """No response arrived within the client deadline."""


class ErpClient:
    async def send_order(self, order: ErpOrder) -> ErpReceipt:
        """Send one order to the ERP."""
```

That is the full documented contract. Anything it does not state is not specified. How this service
handles the gaps:

| Outcome | Is the order in the ERP? | What we do |
|---|---|---|
| `ErpReceipt` | Yes | `sent` |
| `ErpRejected` | No | `erp_rejected`, reason stored, no retry |
| `ErpUnavailable` | No, there was no connection | Retry with backoff (5 s, doubling, at most 5 min), without limit |
| `ErpTimeout` | **Unknown** | `delivery_unknown`, a planner checks the ERP |
| Any other exception, or the worker dies mid-call | **Unknown** | `delivery_unknown`, a planner checks the ERP |
