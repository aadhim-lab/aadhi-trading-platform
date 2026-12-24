# 0026. Alerts are made from events, in the control service

Status: Accepted, 23 December 2026

## Context

Version 3.0 (sections 6 and 17) asks for alerts on risk rejections, unknown orders and old
data. Server monitoring tells the operator when a machine or a service is in trouble; it says
nothing to the people who trade. Every client needs the same list, with the same rules about
who may see what.

## Decision

- **The control service keeps the alerts**, because it already knows who may see which
  account. It never asks another service: alerts are made only from events that the risk
  service and the order manager publish (`risk.decision/v1`, `risk.halt/v1`,
  `order.state/v1`), delivered as ADR 0023 describes. An alert can never change a decision or
  an order.
- **Conditions and moments.** A halt and an order in state `UNKNOWN` are conditions: the alert
  stays open until the event that ends it, whoever has seen it. A refused order is a moment:
  repeats for the same account and reasons are counted on one open alert, and acknowledging
  it closes it. This is what keeps a misbehaving bot from producing thousands of alerts.
- **Old market data is reported when it stops an order** (the risk engine's `STALE_DATA`
  reason). A refusal because of a halt or an unknown order raises nothing of its own, because
  the halt or the order already has an alert.
- **Who sees what** follows accounts: overseers see every alert, anyone else those about the
  workspace and their assigned accounts. An acknowledgement goes into the audit trail.

- **A reached price alert (0028) is a price notice, not an alert.** It is personal: only its
  owner sees it, whatever role anyone else holds. It has its own list and its own count
  (`GET /v1/price-notices`), and the bell shows both. Adding it to the alert list would have
  added values to enums that `/v1` clients already read, which the contract check refuses.

- **A loss limit that was reached is an account notice** (`GET /v1/account-notices`), for the
  same reason. It opens and closes with the risk engine's `risk.limit/v1` events. Its `kind`
  is text and not an enum, so later kinds need no new list.

## Consequences

- Clients read `GET /v1/alerts`; its counts are for a badge. Live updates come with the stream.
- An alert arrives a moment after the event (the relay's half second), not in the same
  transaction as the decision. The order and halt themselves are never delayed by it.
- A platform-wide halt has no tenant and is not delivered by the beta's relay. Nobody can
  create one in the beta, because the platform support role is granted to nobody. This must
  be solved before that role is.
- Not covered: feeds that go stale while nobody trades, differences in P&L, drift, and
  messages outside the product (email or push).
