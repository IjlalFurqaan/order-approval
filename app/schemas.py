from datetime import date, datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from app.models import Status

# PostgreSQL cannot store the NUL character in text, so we refuse it here.
PgText = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]


class ProposalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    vendor_id: str
    item_id: str
    quantity: int
    delivery_date: date
    status: Status
    approved_by: str | None
    approved_at: datetime | None
    created_at: datetime
    attempts: int
    next_attempt_at: datetime | None
    erp_reference: str | None
    last_error: str | None
    resolved_by: str | None
    resolved_at: datetime | None


class ProposalPage(BaseModel):
    items: list[ProposalOut]
    total: int  # number of matching rows on all pages
    next_cursor: str | None


class DeliveryResolution(BaseModel):
    """What a planner found when they checked the ERP for an order."""

    # Refuse unknown fields. Otherwise a misspelled `erp_reference` could send the order twice.
    model_config = ConfigDict(extra="forbid")

    found_in_erp: bool
    erp_reference: (
        Annotated[PgText, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
        | None
    ) = None

    @model_validator(mode="after")
    def reference_matches_finding(self) -> Self:
        if self.found_in_erp != (self.erp_reference is not None):
            raise ValueError("erp_reference is required if, and only if, found_in_erp is true")
        return self
