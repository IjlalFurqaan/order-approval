from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser, Planner
from app.config import BUSINESS_TIMEZONE
from app.db import get_session
from app.delivery_dates import next_open_day
from app.models import OrderProposal, Status, VendorCalendar
from app.pagination import InvalidCursor, SortField, SortOrder, encode_cursor, paginate
from app.schemas import DeliveryResolution, PgText, ProposalOut, ProposalPage

app = FastAPI(title="Order approval")

Session = Annotated[AsyncSession, Depends(get_session)]


@app.get("/healthz")
async def healthz(session: Session) -> dict[str, str]:
    await session.execute(select(1))
    return {"status": "ok"}


@app.get("/proposals")
async def list_proposals(
    session: Session,
    _: CurrentUser,
    vendor_id: PgText | None = None,
    status: Annotated[list[Status] | None, Query()] = None,
    sort: SortField = SortField.DELIVERY_DATE,
    order: SortOrder = SortOrder.ASC,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
) -> ProposalPage:
    query = select(OrderProposal)
    if vendor_id is not None:
        query = query.where(OrderProposal.vendor_id == vendor_id)
    if status:
        query = query.where(OrderProposal.status.in_(status))

    try:
        page_query = paginate(query, sort, order, cursor)
    except InvalidCursor as error:
        raise HTTPException(400, str(error)) from error

    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = (await session.scalars(page_query.limit(limit + 1))).all()  # 1 extra: is there more?
    page = rows[:limit]
    return ProposalPage(
        items=[ProposalOut.model_validate(row) for row in page],
        total=total or 0,
        next_cursor=encode_cursor(page[-1], sort, order) if len(rows) > limit else None,
    )


@app.get("/proposals/{proposal_id}")
async def get_proposal(proposal_id: UUID, session: Session, _: CurrentUser) -> ProposalOut:
    proposal = await session.get(OrderProposal, proposal_id)
    if proposal is None:
        raise HTTPException(404, "Proposal not found")
    return ProposalOut.model_validate(proposal)


@app.post("/proposals/{proposal_id}/approve")
async def approve_proposal(proposal_id: UUID, session: Session, user: Planner) -> ProposalOut:
    """Approve a proposal. The worker looks for `approved` orders and sends them to the ERP."""
    proposal = await _lock_proposal(session, proposal_id, expected=Status.PENDING)
    await _check_delivery_date(session, proposal)

    now = datetime.now(UTC)
    proposal.status = Status.APPROVED
    proposal.approved_by = user.id
    proposal.approved_at = now
    proposal.next_attempt_at = now
    await session.commit()
    return ProposalOut.model_validate(proposal)


@app.post("/proposals/{proposal_id}/resolve-delivery")
async def resolve_delivery(
    proposal_id: UUID, resolution: DeliveryResolution, session: Session, user: Planner
) -> ProposalOut:
    """Record what a planner found in the ERP for a `delivery_unknown` order.

    Found: the order becomes `sent`. Not found: the worker sends it again. This is safe only
    because a person has checked that the first attempt did not arrive.
    """
    proposal = await _lock_proposal(session, proposal_id, expected=Status.DELIVERY_UNKNOWN)

    now = datetime.now(UTC)
    if resolution.found_in_erp:
        proposal.status = Status.SENT
        proposal.erp_reference = resolution.erp_reference
        proposal.last_error = None
    else:
        proposal.status = Status.APPROVED
        proposal.next_attempt_at = now
    proposal.resolved_by = user.id
    proposal.resolved_at = now
    await session.commit()
    return ProposalOut.model_validate(proposal)


async def _lock_proposal(
    session: AsyncSession, proposal_id: UUID, expected: Status
) -> OrderProposal:
    """Load a proposal and lock it, so that requests for the same proposal take turns."""
    proposal = await session.get(OrderProposal, proposal_id, with_for_update=True)
    if proposal is None:
        raise HTTPException(404, "Proposal not found")
    if proposal.status != expected:
        raise HTTPException(
            409,
            {
                "code": "wrong_status",
                "message": f"Proposal is {proposal.status}, expected {expected}",
                "status": proposal.status,
                "approved_by": proposal.approved_by,
            },
        )
    return proposal


async def _check_delivery_date(session: AsyncSession, proposal: OrderProposal) -> None:
    earliest = max(proposal.delivery_date, datetime.now(BUSINESS_TIMEZONE).date())
    rows = await session.scalars(
        select(VendorCalendar).where(
            VendorCalendar.vendor_id == proposal.vendor_id,
            VendorCalendar.calendar_date >= earliest,
        )
    )
    suggestion = next_open_day({row.calendar_date: row.is_open for row in rows}, earliest)
    if suggestion != proposal.delivery_date:
        raise HTTPException(
            409,
            {
                "code": "delivery_date_not_possible",
                "message": f"{proposal.vendor_id} cannot deliver on {proposal.delivery_date}",
                "next_open_day": suggestion.isoformat() if suggestion else None,
            },
        )
