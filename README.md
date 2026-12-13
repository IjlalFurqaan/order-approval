# Order approval and ERP publishing

Planners look through order proposals and approve them. A background program, the worker, then sends
the approved orders to the ERP.

## Run

Make sure Docker is running, then:

```bash
git clone https://github.com/IjlalFurqaan/order-approval.git
cd order-approval
docker compose up --build
```

`make dev` does the same.

This one command starts everything:

- a PostgreSQL database
- sample data: 2,000 proposals and a 120-day calendar for 8 vendors
- the API on <http://localhost:8000>, with interactive docs at <http://localhost:8000/docs>
- the worker, which sends approved orders to a fake ERP

It is ready when the log says `Uvicorn running`. The fake ERP gives random results (accepted, rejected,
unavailable or timeout), so you can see every status.

### Try it

There is no real login. Each request says who the user is in two headers. `anna` is just an example name,
and `planner` is the role that is allowed to approve.

**In the browser:** open <http://localhost:8000/docs>, choose an endpoint, click "Try it out", and enter
`anna` and `planner` in the two header fields.

**In the terminal:** open a second terminal (bash or zsh) and run the commands below.

List the five largest pending orders of one vendor:

```bash
H=(-s -H X-User-Id:anna -H X-User-Role:planner)
API=localhost:8000/proposals
curl "${H[@]}" "$API?status=pending&vendor_id=V-TEVA&sort=quantity&order=desc&limit=5"
```

Approve one:

```bash
ID=$(curl "${H[@]}" "$API?status=pending&limit=1" | grep -o '"id":"[^"]*"' | cut -d'"' -f4)
curl "${H[@]}" -X POST "$API/$ID/approve"
```

The status is now `approved`. Wait a few seconds and look at it again:

```bash
curl "${H[@]}" "$API/$ID"
```

It is usually `sent` now. It can also be `erp_rejected` or `delivery_unknown`, or still `approved` if the
ERP was unavailable and the worker will try again.

List the orders that a person must look at:

```bash
curl "${H[@]}" "$API?status=erp_rejected&status=delivery_unknown&limit=5"
```

Say that one of them was not found in the ERP, so the worker sends it again:

```bash
ID=$(curl "${H[@]}" "$API?status=delivery_unknown&limit=1" | grep -o '"id":"[^"]*"' | cut -d'"' -f4)
curl "${H[@]}" -X POST "$API/$ID/resolve-delivery" -H 'Content-Type: application/json' -d '{"found_in_erp": false}'
```

Sometimes an approval returns the error `delivery_date_not_possible`. This is on purpose: a few sample
orders have a delivery date on which the vendor is closed.

### Stop or start over

`docker compose down` stops the service and keeps the data. `docker compose down -v` also deletes the
data, so the next start seeds again.

### If it does not start

| Message | Fix |
|---|---|
| `failed to connect to the docker API` or `Cannot connect to the Docker daemon` | Docker is installed but not running. Open Docker Desktop, or run `colima start` if you use Colima on macOS. |
| `port is already allocated` or `address already in use` | Another program uses port 8000 (API) or 15432 (test database). Stop it and try again. |
| `libatomic.so.1: cannot open shared object file` (`make check` on a small Linux system) | Run `sudo apt install libatomic1`. |

## Test

You need Docker (running) and [uv](https://docs.astral.sh/uv/getting-started/installation/). uv installs
Python and the packages for you.

```bash
make test
make check
```

- `make test` starts a temporary PostgreSQL on port 15432 and runs all tests.
- `make check` checks code style (ruff) and types (pyright, strict mode).

The tests use a real PostgreSQL, not mocks. Some of them check what happens when many things run at
once: for example, 20 planners approve the same proposal, or 10 workers send orders from the same
queue. The tests do not change the data of the running service.

The test database keeps running after the tests. To stop it, and the service if it is running, use
`docker compose --profile test down`.

### Without Docker

You can use your own PostgreSQL. The tests delete all tables, so they only run if the database name ends
in `_test`:

```bash
TEST_DATABASE_URL=postgresql+asyncpg://user:pw@localhost:5432/orders_test uv run pytest
```

To run the service, set `DATABASE_URL` and run these three commands, the last two in separate terminals:

```bash
uv run python -m app.seed
uv run uvicorn app.main:app
uv run python -m app.worker
```

## API

| Endpoint | Who | What it does |
|---|---|---|
| `GET /proposals` | planner, viewer | Lists proposals. Filter by `vendor_id`, `status` (repeatable); `sort` by `delivery_date`, `created_at`, `quantity`, `vendor_id`; `order`, `limit`, `cursor` |
| `GET /proposals/{id}` | planner, viewer | Shows one proposal |
| `POST /proposals/{id}/approve` | planner | Approves a proposal. Returns error 409 if it is not pending, or if the vendor is closed that day (with the `next_open_day`) |
| `POST /proposals/{id}/resolve-delivery` | planner | Records what a planner found in the ERP for a `delivery_unknown` order: `{"found_in_erp": true, "erp_reference": "…"}` or `{"found_in_erp": false}` |

The headers `X-User-Id` and `X-User-Role` (`planner` or `viewer`) say who the user is. They stand in for
a real login system.

## How delivery works

```
pending ──approve──> approved ──claim──> sending ──receipt──────────> sent
                        ^                   ├──ErpRejected──────────> erp_rejected
                        ├──ErpUnavailable───┤
                        │                   └──timeout / crash / ?──> delivery_unknown
                        └───────────────"not in the ERP"────────────────────┤
                                                        sent <──"in the ERP"┘
```

- **The database is the queue.** Approving saves the status `approved`, and the worker looks for orders
  with that status. No separate queue is needed, so an approved order cannot get lost between two systems.
- **Only one approval wins.** If two planners approve the same proposal at the same time, the first one
  succeeds and the other gets error 409.
- **Only one worker takes each order.** Workers lock the order they take (`FOR UPDATE SKIP LOCKED`), so
  you can run several: `docker compose up --scale worker=3`.
- **We save `sending` before we call the ERP.** If the worker crashes during the call, we still know that
  the order may have been sent. After two minutes it becomes `delivery_unknown`. It is not sent again.
- **We only retry when we know the order did not arrive.** After a timeout we cannot know. Sending again
  could create the order twice, and not sending could lose it. So we stop and ask a person to check.

[ERP.md](ERP.md) lists what we do for each ERP result. [ASSUMPTIONS.md](ASSUMPTIONS.md) explains why.

## Files

| File | What it contains |
|---|---|
| `app/main.py` | API endpoints |
| `app/schemas.py` | What the API accepts and returns |
| `app/auth.py` | Who the user is (stand-in for a real login) |
| `app/pagination.py` | Sorting and pages |
| `app/delivery_dates.py` | Finds the next day a vendor is open |
| `app/worker.py` | Sends orders to the ERP |
| `app/erp.py`, `app/fake_erp.py` | ERP interface and the fake ERP |
| `app/models.py` | Database tables and statuses |
| `app/db.py`, `app/config.py` | Database connection and settings |
| `app/seed.py` | Creates the tables and sample data |
| `tests/` | Tests |
