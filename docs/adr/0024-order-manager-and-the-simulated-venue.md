# 0024. Order manager: risk first, a signed record, one send, and a simulated venue

Status: Accepted, 23 December 2026

## Context

Version 3.0 section 10 requires an order manager with the full order state machine,
durable idempotency, and a rule that an order whose outcome is unknown is reconciled and
never sent again. Execution plan rules 1, 2 and 5: the only venue is the simulated one,
every intent passes the separate risk service, and a signed Passport event exists before an
intent is released.

## Decision

- **One path to the venue.** `aadhi_oms.orders.core.Oms.process` is the only code that
  hands an order to the venue. It runs: store as `CREATED`; start the record for an order
  placed by hand; ask risk; store `APPROVED`; ask risk to confirm just before sending; store
  `SUBMITTING`; call the venue. A step that cannot be completed ends the order. Nothing is
  sent on a rejection, an unreachable risk service, an approval with no reservation, or an
  approval with no signed record.
- **Who writes what in the Passport.** The order manager records the candidate of a manual
  order (`manual-order@1`, with no model, signal, edge or confidence) and, after approval,
  order states and fills. The risk service records its own decision and the final decision,
  inside the transaction that makes the reservation; if the Passport cannot sign an
  approval, risk drops the reservation and answers no. The approval's event hash comes back
  on the risk decision (`passport_event_hash`) and the order manager refuses an approval
  without it. An order risk rejected has no order events: its record ends at the rejection.
- **Stored before sent.** `SUBMITTING` is committed before the venue is called. If the call
  fails or the process stops, the order becomes `UNKNOWN`, risk locks its reservation, and
  the account takes no new exposure. The worker then asks the venue. Found: the order
  carries on from what the venue reports. Not known to the venue: it ends as `REJECTED` and
  the reservation is given back. It is never submitted a second time.
- **The client order ID is the idempotency key that matters.** `(tenant, account,
  client_order_id)` is unique. The same request again returns the same order; the same ID
  with other terms is refused with 409.
- **A venue report is applied, not trusted to arrive once.** `Oms.apply` takes the venue's
  view of an order under the order's row lock. A fill is inserted with
  `ON CONFLICT DO NOTHING` on `(tenant, venue, account, venue_execution_id)`, so a report
  delivered twice changes nothing. Fills that would exceed the order's quantity roll the
  whole report back.
- **Follow-ups are written with the change they report.** What risk and the Passport must
  still be told (a fill, an ending, an order state) goes into `follow_ups` in the same
  transaction, and is delivered in order per order until accepted. A refusal about the
  thing itself (404, 409, 422, 423) is kept on the row for reconciliation and does not
  block later follow-ups; anything else is retried.
- **Cancel is a request.** The order is `CANCEL_PENDING` until the venue answers; a fill
  that got there first stands.
- **Replace is a new order.** The new terms are previewed with risk while the old order
  still works, so a refusal changes nothing. Then the old order is cancelled, and only if
  it ended as `CANCELED` with no further fill is the new order (its own intent, risk
  decision, reservation and record) processed. Otherwise nothing is sent and the caller
  gets 409. Both orders never work at the venue together.
- **Halts are pulled.** Each worker pass reads the tenant's active halts from the risk
  service and cancels the resting orders they cover, unless the halt says not to. New
  orders are refused by risk itself, at the decision and again at the confirmation.
- **The venue is a simulation in memory** (`adapters/paper`, schedule `paper-v1`). It fills
  against the platform's quotes: the spread is paid in the price, the quoted size limits
  each fill, a market order walks worse prices and then runs out of depth, and a stale or
  missing quote fills nothing. The same orders and quotes give the same fills and execution
  IDs. It has no network client. After a restart the order manager gives it back the orders
  that were resting.
- **The worker finds work across tenants read-only.** With the transaction setting
  `app.oms_worker` on, a transaction may read `orders` and `follow_ups` of every tenant to
  learn which tenants have work. Every change is made in that tenant's own transaction
  under row-level security, as in ADR 0023 for the outbox relay.

- **Every step of the worker pass stands alone.** Prices, the venue, risk or the Passport
  being out of reach fails only the step that needs it. Follow-ups are delivered before and
  after the other steps and halts are enforced before orders are looked after, so a halt is
  carried out and an `UNKNOWN` order is reported to risk during an outage. A price that
  cannot be fetched is no price: nothing fills. An order that becomes `UNKNOWN` inside a
  request is reported to risk before the request returns.
- **Rebalancing proposals** (`proposeRebalance`, V3-09.07 and V3-09.19). A proposal is the
  list of orders that would bring an account to target weights, and it places nothing.
  The arithmetic (`rebalance/plan.py`) is pure: each target is a share of the capital, and a
  trade is rounded towards doing less, so it never buys or sells past a target and never
  sells what is not held. The bounds are hard and are not optimised away. The mandate must
  be approved, unexpired, for this account and strategy version; the capital is at most the
  mandate's; an instrument the mandate does not name is blocked. Every proposed order is
  then shown to the risk service as an order under that mandate, and one that risk would
  refuse is listed as blocked with its reasons, not made smaller until it fits. Holdings
  are read from the ledger with the caller's own token. A person who agrees submits the
  orders, and each is decided by risk again like any other order.

## Consequences

- A replace near a limit can be refused although it would reduce exposure, because the
  preview counts the old order's reservation as well. This errs towards refusing.
- Between the preview and the new order's decision the answer can change; then the old
  order is already cancelled and the new one is rejected. The caller sees the rejection.
- Fills reach the ledger as `trade.fill/v1` through the shared relay, not by a direct call.
- Bots (WP-15, WP-16) submit through the same `Oms.create` and `Oms.process`; there is no
  second way in.
