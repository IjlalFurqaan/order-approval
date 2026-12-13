import base64
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient

from app.models import Status
from tests.conftest import VIEWER, MakeProposal, today


async def all_pages(client: AsyncClient, **params: str | int) -> list[dict[str, object]]:
    items: list[dict[str, object]] = []
    while True:
        response = await client.get("/proposals", params=params)
        assert response.status_code == 200, response.text
        items += response.json()["items"]
        cursor = response.json()["next_cursor"]
        if cursor is None:
            return items
        params["cursor"] = cursor


async def test_filters_by_vendor_and_status(
    client: AsyncClient, make_proposal: MakeProposal
) -> None:
    wanted = await make_proposal(vendor_id="V-2")
    await make_proposal(vendor_id="V-1")
    await make_proposal(vendor_id="V-2", status=Status.APPROVED)

    response = await client.get("/proposals", params={"vendor_id": "V-2", "status": "pending"})

    assert [item["id"] for item in response.json()["items"]] == [str(wanted.id)]
    assert response.json()["total"] == 1


async def test_status_filter_accepts_several_values(
    client: AsyncClient, make_proposal: MakeProposal
) -> None:
    await make_proposal()
    await make_proposal(status=Status.ERP_REJECTED)
    await make_proposal(status=Status.DELIVERY_UNKNOWN)

    response = await client.get("/proposals?status=erp_rejected&status=delivery_unknown")

    assert response.json()["total"] == 2


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("sort", ["delivery_date", "created_at", "quantity", "vendor_id"])
async def test_paging_returns_every_row_once_in_order(
    client: AsyncClient, make_proposal: MakeProposal, sort: str, order: str
) -> None:
    # Many rows have equal values, as in a real nightly batch.
    batch = datetime(2026, 1, 5, 1, 0, 0, 123456, tzinfo=UTC)
    for n in range(25):
        await make_proposal(
            vendor_id=f"V-{n % 3}",
            quantity=n % 4 + 1,
            delivery_date=today() + timedelta(days=n % 5),
            created_at=batch + timedelta(microseconds=n % 2),
        )

    items = await all_pages(client, sort=sort, order=order, limit=4)

    keys = [(item[sort], item["id"]) for item in items]
    assert len(set(keys)) == 25
    assert keys == sorted(keys, reverse=order == "desc")


async def test_approving_while_paging_does_not_skip_rows(
    client: AsyncClient, make_proposal: MakeProposal
) -> None:
    for n in range(6):
        await make_proposal(quantity=n + 1)
    params = {"status": "pending", "sort": "quantity", "limit": 3}

    first = (await client.get("/proposals", params=params)).json()
    for item in first["items"]:
        assert (await client.post(f"/proposals/{item['id']}/approve")).status_code == 200
    second = await client.get("/proposals", params=params | {"cursor": first["next_cursor"]})

    assert [item["quantity"] for item in second.json()["items"]] == [4, 5, 6]


async def test_bad_cursors_are_rejected(client: AsyncClient, make_proposal: MakeProposal) -> None:
    for n in range(2):
        await make_proposal(quantity=n + 1)
    page = await client.get("/proposals", params={"sort": "quantity", "limit": 1})
    cursor = page.json()["next_cursor"]

    for params in (
        {"cursor": "nonsense"},
        {"cursor": "MQ=="},
        {"cursor": cursor, "sort": "created_at"},
    ):
        assert (await client.get("/proposals", params=params)).status_code == 400


async def test_unknown_sort_column_is_rejected(client: AsyncClient) -> None:
    response = await client.get("/proposals", params={"sort": "id; DROP TABLE order_proposals"})
    assert response.status_code == 422


async def test_nul_characters_are_rejected(client: AsyncClient) -> None:
    """PostgreSQL cannot store NUL in text, so the API must refuse it."""
    position = ["vendor_id", "asc", "V\x00", str(uuid4())]
    cursor = base64.urlsafe_b64encode(json.dumps(position).encode()).decode()

    by_vendor = await client.get("/proposals", params={"vendor_id": "V\x00"})
    by_cursor = await client.get("/proposals", params={"sort": "vendor_id", "cursor": cursor})

    assert (by_vendor.status_code, by_cursor.status_code) == (422, 400)


async def test_viewer_can_browse_but_anonymous_cannot(
    client: AsyncClient, make_proposal: MakeProposal
) -> None:
    proposal = await make_proposal()
    for url in ("/proposals", f"/proposals/{proposal.id}"):
        assert (await client.get(url, headers=VIEWER)).status_code == 200
        assert (await client.get(url, headers={"X-User-Role": ""})).status_code == 401
