import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient

from app.db import Sessions
from app.models import OrderProposal, Status, VendorCalendar
from tests.conftest import VENDOR, VIEWER, MakeProposal, today


async def test_approve_records_who_and_queues_the_order(
    client: AsyncClient, make_proposal: MakeProposal
) -> None:
    proposal = await make_proposal()

    response = await client.post(f"/proposals/{proposal.id}/approve")

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["approved_by"]) == ("approved", "anna")
    assert body["approved_at"] is not None
    assert body["next_attempt_at"] is not None


async def test_concurrent_approvals_have_exactly_one_winner(
    client: AsyncClient, make_proposal: MakeProposal
) -> None:
    proposal = await make_proposal()

    responses = await asyncio.gather(
        *(
            client.post(
                f"/proposals/{proposal.id}/approve",
                headers={"X-User-Id": f"planner-{n}", "X-User-Role": "planner"},
            )
            for n in range(20)
        )
    )

    assert sorted(r.status_code for r in responses) == [200] + [409] * 19
    winner = next(r.json()["approved_by"] for r in responses if r.status_code == 200)
    stored = (await client.get(f"/proposals/{proposal.id}")).json()
    assert stored["approved_by"] == winner
    assert {r.json()["detail"]["approved_by"] for r in responses if r.status_code == 409} == {
        winner
    }


async def test_viewer_cannot_approve(client: AsyncClient, make_proposal: MakeProposal) -> None:
    proposal = await make_proposal()

    response = await client.post(f"/proposals/{proposal.id}/approve", headers=VIEWER)

    assert response.status_code == 403
    assert (await client.get(f"/proposals/{proposal.id}")).json()["status"] == "pending"


async def test_unknown_proposal(client: AsyncClient) -> None:
    assert (await client.post(f"/proposals/{uuid4()}/approve")).status_code == 404


async def test_closed_delivery_date_is_refused_with_a_suggestion(
    client: AsyncClient, make_proposal: MakeProposal, sessions: Sessions
) -> None:
    proposal = await make_proposal()
    async with sessions.begin() as session:
        day = await session.get_one(VendorCalendar, (VENDOR, proposal.delivery_date))
        day.is_open = False

    response = await client.post(f"/proposals/{proposal.id}/approve")

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "delivery_date_not_possible"
    assert detail["next_open_day"] == (proposal.delivery_date + timedelta(days=1)).isoformat()
    assert (await client.get(f"/proposals/{proposal.id}")).json()["status"] == "pending"


async def test_past_delivery_date_is_refused(
    client: AsyncClient, make_proposal: MakeProposal, sessions: Sessions
) -> None:
    yesterday = today() - timedelta(days=1)
    proposal = await make_proposal(delivery_date=yesterday)
    async with sessions.begin() as session:
        session.add(VendorCalendar(vendor_id=VENDOR, calendar_date=yesterday, is_open=True))

    response = await client.post(f"/proposals/{proposal.id}/approve")

    assert response.status_code == 409
    assert response.json()["detail"]["next_open_day"] == today().isoformat()


async def test_vendor_without_calendar_is_refused(
    client: AsyncClient, make_proposal: MakeProposal
) -> None:
    proposal = await make_proposal(vendor_id="V-NO-CALENDAR")

    response = await client.post(f"/proposals/{proposal.id}/approve")

    assert response.status_code == 409
    assert response.json()["detail"]["next_open_day"] is None


async def test_resolve_found_in_erp_marks_it_sent(
    client: AsyncClient, make_proposal: MakeProposal
) -> None:
    proposal = await make_proposal(status=Status.DELIVERY_UNKNOWN)

    response = await client.post(
        f"/proposals/{proposal.id}/resolve-delivery",
        json={"found_in_erp": True, "erp_reference": "ERP-7"},
    )

    body = response.json()
    assert (body["status"], body["erp_reference"], body["resolved_by"]) == ("sent", "ERP-7", "anna")


async def test_concurrent_resolutions_requeue_only_once(
    client: AsyncClient, make_proposal: MakeProposal
) -> None:
    proposal = await make_proposal(status=Status.DELIVERY_UNKNOWN)
    url = f"/proposals/{proposal.id}/resolve-delivery"

    responses = await asyncio.gather(
        *(client.post(url, json={"found_in_erp": False}) for _ in range(5))
    )

    assert sorted(r.status_code for r in responses) == [200, 409, 409, 409, 409]


@pytest.mark.parametrize("status", [s for s in Status if s is not Status.DELIVERY_UNKNOWN])
async def test_only_unknown_deliveries_can_be_resolved(
    client: AsyncClient, make_proposal: MakeProposal, status: Status
) -> None:
    proposal: OrderProposal = await make_proposal(status=status, erp_reference="ERP-1")

    response = await client.post(
        f"/proposals/{proposal.id}/resolve-delivery", json={"found_in_erp": False}
    )

    assert response.status_code == 409


async def test_resolution_must_be_consistent(
    client: AsyncClient, make_proposal: MakeProposal
) -> None:
    proposal = await make_proposal(status=Status.DELIVERY_UNKNOWN)
    url = f"/proposals/{proposal.id}/resolve-delivery"

    assert (await client.post(url, json={"found_in_erp": True})).status_code == 422
    contradictory = {"found_in_erp": False, "erp_reference": "ERP-7"}
    assert (await client.post(url, json=contradictory)).status_code == 422
    assert (await client.post(url, json={"found_in_erp": False}, headers=VIEWER)).status_code == 403


@pytest.mark.parametrize(
    "body",
    [
        {"found_in_erp": False, "erp_ref": "ERP-7"},  # misspelled: must not be sent again
        {"found_in_erp": True, "erp_reference": "ERP\x007"},  # PostgreSQL cannot store NUL
    ],
)
async def test_invalid_resolution_leaves_the_order_alone(
    client: AsyncClient, make_proposal: MakeProposal, body: dict[str, object]
) -> None:
    proposal = await make_proposal(status=Status.DELIVERY_UNKNOWN)

    response = await client.post(f"/proposals/{proposal.id}/resolve-delivery", json=body)

    assert response.status_code == 422
    stored = (await client.get(f"/proposals/{proposal.id}")).json()
    assert stored["status"] == "delivery_unknown"
