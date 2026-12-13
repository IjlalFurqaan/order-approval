# Assumptions and open questions

Ranked by how much the answer would change the design.

## 1. Does the ERP de-duplicate on `order_id`, or can we look an order up? (ERP team)

**Assumed:** Neither. The contract does not mention it, and guessing wrong means a vendor ships twice.
So a timeout is never retried. The order becomes `delivery_unknown` and a planner checks the ERP and
records what they found.

**If wrong:** Nothing breaks, but planners do needless work, so this is the first thing to ask.
- *It de-duplicates:* treat timeouts like `ErpUnavailable` and requeue stale sends. A few lines in
  `record_result` and `park_stale_sends`. `order_id` is already the same on every attempt.
- *It has a lookup:* the worker can settle unknown orders itself. About half a day.

## 2. How often do timeouts happen, and who checks them? (ERP team, planners)

**Assumed:** Rarely, and planners can see orders in the ERP. `GET /proposals?status=delivery_unknown`
is their worklist. Nothing alerts them.

**If wrong:** If timeouts are common, manual checking does not scale and question 1 becomes a blocker
for going live. If planners have no ERP access, `resolve-delivery` needs another role: cheap.

A planner who checks too early, while the ERP is still processing the order, can still cause a
duplicate. We would need to know how long the ERP can take to show an order.

## 3. Is one proposal one ERP order? (product owner, ERP team)

**Assumed:** Yes. `ErpOrder` carries exactly one item, so the mapping is one to one.

**If wrong:** This is the **expensive** one. If approved lines must be combined per vendor and delivery
date, delivery state has to move from the proposal row to a separate `erp_orders` table, with a rule
for when a group closes. Two to three days. Claiming, retrying and parking would carry over.

## 4. What does the nightly batch do with proposals that are still pending? (product owner)

**Assumed:** It only inserts new rows, and never changes a row a planner may be looking at. "Not sent
twice" therefore means one *proposal* is never sent twice.

**If wrong:**
- *It proposes the same need again the next night:* a planner could approve both and order double, which
  this service would not notice. It needs a superseded or expired status, set by the batch: about a day.
- *It updates pending rows in place:* a planner could approve a quantity they never saw. Approve would
  need to take the version the planner was shown: a few hours.

## 5. What should happen when the delivery date is not possible? (planners, product owner)

**Assumed:** Refuse the approval and return the vendor's next open day. A date is possible if it is today
or later and the calendar marks it open. A date missing from the calendar counts as closed. We do not
move the date silently, because a later delivery of medicines is the planner's decision.

**If wrong:** Cheap either way. The rule lives in `_check_delivery_date` and `next_open_day`. The gap is
that a planner cannot yet *act* on the suggestion (see "Not built"). Also unknown: whether vendors have
a lead time or order cut-off, which would be one extra condition.

## 6. Can an approval be withdrawn? (planners)

**Assumed:** No. Delivery starts within about a second.

**If wrong:** Cancelling an order that is still `approved` is a small endpoint. Giving planners a grace
period means setting `next_attempt_at` a few minutes ahead. Cancelling after `sent` needs an ERP
interface that does not exist.

## 7. Is a rejection final, and how long should we keep retrying an outage? (ERP team)

**Assumed:** A rejection is final, because sending the same order again would get the same answer. Retries
during an outage never give up, since giving up would lose an approved order.

**If wrong:** Both are small changes in `record_result`. After an outage of several days, an order could
be sent with a delivery date that has passed; we do not re-check the date before sending.

## Decided without asking (cheap to reverse)

- A second approval gets a 409 naming the first approver, even if it is the same person.
- Any planner can approve any vendor, with no limit on quantity or value.
- "Today" is in `Europe/Amsterdam`, set by `BUSINESS_TIMEZONE`.
- Pages use a cursor, not page numbers: approving removes rows from the pending list, and with `OFFSET`
  the next page would skip some. The cost is that the UI cannot jump to page 7.
- The worker polls once a second. For a few thousand orders a day a message broker adds nothing.

## Known remaining risk

If a worker process is frozen for over two minutes between claiming an order and calling the ERP, the
order is parked, and a planner may resend it before the first worker wakes up and sends it too. Only
de-duplication in the ERP (question 1) closes this completely.

## Not built

In the order I would do them:

1. **Approve with a corrected delivery date**, so a planner can act on `next_open_day`.
2. **Reject a proposal.** The brief only mentions approving, but a review queue needs a way to say no.
3. **Alerting** on `delivery_unknown`, `erp_rejected` and the age of the oldest `approved` order.
4. **A history table** of attempts and decisions. The row keeps only the latest error and resolver, and
   earlier ones are only in the logs. Probably required for audit in a pharmacy setting.
5. **Database migrations** (Alembic). The seed script creates the tables, which is fine until there is
   data to keep.
6. **Bulk approve**, a likely planner request with a few thousand rows a night.
7. **Resend after a rejection**, once the cause is fixed in the ERP.
