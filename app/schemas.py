from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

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
