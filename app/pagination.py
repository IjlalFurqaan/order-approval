"""Splits the proposal list into pages.

When a planner approves a proposal, it leaves the pending list and the rows below it move up. With
page numbers (OFFSET), the next page would then skip some rows. So we use a cursor instead: it
remembers the last row the planner saw, and the next page starts after that row.
"""

import base64
import json
from datetime import date
from enum import StrEnum
from typing import Annotated, Any
from uuid import UUID

from pydantic import AwareDatetime, Field, TypeAdapter
from sqlalchemy import ColumnElement, Select, tuple_

from app.models import OrderProposal
from app.schemas import PgText


class SortField(StrEnum):
    DELIVERY_DATE = "delivery_date"
    CREATED_AT = "created_at"
    QUANTITY = "quantity"
    VENDOR_ID = "vendor_id"


class SortOrder(StrEnum):
    ASC = "asc"
    DESC = "desc"


# The columns a user can sort by, and the type used to check each value inside a cursor.
SORT_COLUMNS: dict[SortField, tuple[Any, TypeAdapter[Any]]] = {
    SortField.DELIVERY_DATE: (OrderProposal.delivery_date, TypeAdapter(date)),
    SortField.CREATED_AT: (OrderProposal.created_at, TypeAdapter(AwareDatetime)),
    SortField.QUANTITY: (
        OrderProposal.quantity,
        TypeAdapter(Annotated[int, Field(ge=0, le=2**31 - 1)]),
    ),
    SortField.VENDOR_ID: (OrderProposal.vendor_id, TypeAdapter(PgText)),
}


class InvalidCursor(ValueError):
    pass


def encode_cursor(last: OrderProposal, sort: SortField, order: SortOrder) -> str:
    _, adapter = SORT_COLUMNS[sort]
    value = adapter.dump_python(getattr(last, sort.value), mode="json")
    return base64.urlsafe_b64encode(
        json.dumps([sort, order, value, str(last.id)]).encode()
    ).decode()


def _after(cursor: str, sort: SortField, order: SortOrder) -> ColumnElement[bool]:
    column, adapter = SORT_COLUMNS[sort]
    try:
        cursor_sort, cursor_order, value, last_id = json.loads(base64.urlsafe_b64decode(cursor))
        position = (adapter.validate_python(value, strict=False), UUID(last_id))
    except (ValueError, TypeError, AttributeError) as error:
        raise InvalidCursor("Malformed cursor") from error
    if (cursor_sort, cursor_order) != (sort, order):
        raise InvalidCursor("Cursor belongs to a different sort order")
    row = tuple_(column, OrderProposal.id)
    return row > position if order is SortOrder.ASC else row < position


def paginate(
    query: Select[OrderProposal], sort: SortField, order: SortOrder, cursor: str | None
) -> Select[OrderProposal]:
    """Sort the query and start after the cursor. Rows with equal values are sorted by `id`."""
    column, _ = SORT_COLUMNS[sort]
    if cursor is not None:
        query = query.where(_after(cursor, sort, order))
    if order is SortOrder.ASC:
        return query.order_by(column.asc(), OrderProposal.id.asc())
    return query.order_by(column.desc(), OrderProposal.id.desc())
