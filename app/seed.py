"""Create the database tables and fill them with sample data.

python -m app.seed           add data only if there are no proposals yet
python -m app.seed --reset   delete everything first, then add new data
"""

import argparse
import asyncio
import random
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select

from app.config import BUSINESS_TIMEZONE
from app.db import engine, sessions
from app.models import Base, OrderProposal, Status, VendorCalendar

PROPOSALS = 2_000
CALENDAR_DAYS = 120
VENDORS = {  # vendor -> days it delivers (Monday is 0)
    "V-ALLOGA": {0, 1, 2, 3, 4},
    "V-BAXTER": {0, 2, 4},
    "V-CENTRAFARM": {0, 1, 2, 3, 4},
    "V-FRESENIUS": {1, 3},
    "V-MEDIQ": {0, 1, 2, 3, 4, 5},
    "V-PFIZER": {0, 1, 2, 3, 4},
    "V-SANDOZ": {0, 1, 2, 3},
    "V-TEVA": {0, 1, 2, 3, 4},
}
PUBLIC_HOLIDAYS = {(1, 1), (4, 27), (5, 5), (12, 25), (12, 26)}  # (month, day)
PACK_SIZES = [10, 12, 24, 50, 100]
# Most orders are pending. The rest give every status filter something to show.
STATUS_WEIGHTS = {
    Status.PENDING: 85,
    Status.SENT: 12,
    Status.ERP_REJECTED: 2,
    Status.DELIVERY_UNKNOWN: 1,
}


def build_calendar(rng: random.Random, today: date) -> list[VendorCalendar]:
    rows: list[VendorCalendar] = []
    for vendor_id, weekdays in VENDORS.items():
        for offset in range(CALENDAR_DAYS):
            day = today + timedelta(days=offset)
            is_open = (
                day.weekday() in weekdays
                and (day.month, day.day) not in PUBLIC_HOLIDAYS
                and rng.random() > 0.02  # sometimes closed for another reason
            )
            rows.append(VendorCalendar(vendor_id=vendor_id, calendar_date=day, is_open=is_open))
    return rows


def build_proposals(
    rng: random.Random, today: date, calendar: list[VendorCalendar]
) -> list[OrderProposal]:
    open_days = {
        vendor: [
            row.calendar_date
            for row in calendar
            if row.vendor_id == vendor
            and row.is_open
            and 2 <= (row.calendar_date - today).days <= 45
        ]
        for vendor in VENDORS
    }
    batch_run = datetime.combine(today, time(hour=1), tzinfo=UTC)
    rows: list[OrderProposal] = []
    for number in range(PROPOSALS):
        vendor_id = rng.choice(list(VENDORS))
        delivery_date = rng.choice(open_days[vendor_id])
        if rng.random() < 0.05:  # a few orders ignore the calendar
            delivery_date = today + timedelta(days=rng.randint(2, 45))
        status = rng.choices(list(STATUS_WEIGHTS), weights=list(STATUS_WEIGHTS.values()))[0]
        # Pending orders are mostly from last night. Reviewed orders are older.
        nights_ago = rng.choice([0, 0, 0, 1]) if status is Status.PENDING else rng.randint(1, 3)
        created_at = batch_run - timedelta(days=nights_ago)
        proposal = OrderProposal(
            vendor_id=vendor_id,
            item_id=f"ITEM-{rng.randint(1, 600):05d}",
            quantity=rng.choice(PACK_SIZES) * rng.randint(1, 40),
            delivery_date=delivery_date,
            status=status,
            created_at=created_at,
        )
        if status is not Status.PENDING:
            proposal.approved_by = rng.choice(["anna", "bram", "chloe"])
            proposal.approved_at = created_at + timedelta(minutes=rng.randint(420, 900))
            proposal.attempts = 1
        if status is Status.SENT:
            proposal.erp_reference = f"ERP-SEED-{number:05d}"
        elif status is Status.ERP_REJECTED:
            proposal.last_error = f"item {proposal.item_id} is blocked for purchasing"
        elif status is Status.DELIVERY_UNKNOWN:
            proposal.last_error = "ERP did not respond in time; the order may have been created"
        rows.append(proposal)
    return rows


async def seed(reset: bool) -> None:
    async with engine.begin() as connection:
        if reset:
            await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)

    async with sessions.begin() as session:
        if await session.scalar(select(OrderProposal.id).limit(1)):
            print("Already seeded; use --reset to start over.")
            return
        rng = random.Random(42)  # noqa: S311
        today = datetime.now(BUSINESS_TIMEZONE).date()
        calendar = build_calendar(rng, today)
        proposals = build_proposals(rng, today, calendar)
        session.add_all([*calendar, *proposals])
        print(f"Seeded {len(proposals)} proposals and {len(calendar)} calendar days.")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="drop all data first")
    await seed(reset=parser.parse_args().reset)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
