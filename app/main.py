from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.db import get_session
from app.models import OrderProposal, Status
from app.pagination import InvalidCursor, SortField, SortOrder, encode_cursor, paginate
from app.schemas import PgText, ProposalOut, ProposalPage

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
