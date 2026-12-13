from datetime import date, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Enum, Index, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Status(StrEnum):
    """
    pending ──approve──> approved ──claim──> sending ──> sent
                            ^                   ├──────> erp_rejected
                            ├──ErpUnavailable───┤
                            └──"not in ERP"── delivery_unknown ──"in ERP"──> sent
    """

    PENDING = "pending"
    APPROVED = "approved"  # waiting for the worker to send it
    SENDING = "sending"  # a worker is sending it to the ERP now
    SENT = "sent"
    ERP_REJECTED = "erp_rejected"
    DELIVERY_UNKNOWN = "delivery_unknown"  # may be in the ERP or not; a person must check


def _values(statuses: type[Status]) -> list[str]:
    return [status.value for status in statuses]


class Base(DeclarativeBase):
    type_annotation_map = {str: Text, datetime: DateTime(timezone=True)}  # noqa: RUF012


class OrderProposal(Base):
    __tablename__ = "order_proposals"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vendor_id: Mapped[str]
    item_id: Mapped[str]
    quantity: Mapped[int]
    delivery_date: Mapped[date]
    status: Mapped[Status] = mapped_column(
        Enum(
            Status,
            name="status_valid",
            native_enum=False,
            create_constraint=True,
            length=32,
            values_callable=_values,
        ),
        default=Status.PENDING,
        server_default=Status.PENDING.value,
    )
    approved_by: Mapped[str | None]
    approved_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    # Delivery details, filled in by the worker.
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None]
    claimed_at: Mapped[datetime | None]
    erp_reference: Mapped[str | None]
    last_error: Mapped[str | None]
    # Who checked the ERP for a delivery_unknown order, and when.
    resolved_by: Mapped[str | None]
    resolved_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint(
            "(status = 'pending') = (approved_by IS NULL)"
            " AND (status = 'pending') = (approved_at IS NULL)",
            name="approval_recorded",
        ),
        CheckConstraint("status <> 'sent' OR erp_reference IS NOT NULL", name="sent_has_reference"),
        Index("ix_proposals_queue", "status", "delivery_date", "id"),
        Index("ix_proposals_vendor", "vendor_id", "status"),
    )


class VendorCalendar(Base):
    __tablename__ = "vendor_calendar"

    vendor_id: Mapped[str] = mapped_column(primary_key=True)
    calendar_date: Mapped[date] = mapped_column(primary_key=True)
    is_open: Mapped[bool]
