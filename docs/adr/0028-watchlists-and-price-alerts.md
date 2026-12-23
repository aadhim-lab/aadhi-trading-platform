# 0028. Watchlists and price alerts

Status: Accepted, 23 December 2026

## Context

People need lists of instruments to follow and to be told when a price reaches a level.
Two services could each end up with a list of alerts: the data service, which knows
prices, and the service that shows notices inside the product. An alert that fires on an
old or closed-market price tells a person something false, and an alert must never turn
into an order.

## Decision

- **Both belong to one person.** A watchlist and a price alert are owned by the signed-in
  user inside their tenant. The owner comes from the verified token. Nobody else can read
  or change them, including an administrator of the same tenant. Another person's ID
  answers 404, the same as an ID that does not exist.
- **The data service owns the rule and its state.** A price alert is `ACTIVE`, `TRIGGERED`
  or `EXPIRED`. The data service does not store the notice a person sees or whether they
  read it. The service that owns notices does, from the event below. There is one list of
  notices, not two.
- **Checked on the server, on a fresh price only.** The checker reads active alerts and
  compares each with a quote that comes from a switched-on connector, has a last price, is
  not stale and belongs to an open market. Anything else is skipped until a later pass.
  `ABOVE` fires at last price at or above the level, `BELOW` at or below, compared as exact
  decimals.
- **It fires once.** Firing changes `ACTIVE` to `TRIGGERED` in one conditional update and
  writes the event in the same transaction, so several checker processes can run together.
  The alert stays quiet until its owner re-arms it.
- **Events.** `market.alert.triggered/v1` and `market.alert.expired/v1` carry the whole
  `PriceAlert`, are partitioned by `price_alert_id` and numbered from 0 per alert. They go
  through the outbox and the shared relay (0023). Until a route exists they wait there.
- **An alert on something without a price source is refused** when it is created (NSE and
  BSE records, a connector that is off), because it could never fire.
- **The checker's database access is narrow.** It has no tenant. With the transaction
  setting `app.alert_evaluator` on it may read active alerts of every tenant and nothing
  else. It changes an alert only inside a transaction scoped to that alert's own tenant.
- **Limits.** 50 watchlists of up to 200 instruments and 200 active alerts per person.
- **Nothing here can place an order.** The module has no path to the order manager, and
  the alert carries no quantity, side or account.

## Consequences

- An alert can be late: it is checked every few seconds, and not at all while its price is
  stale or its market is closed. It is never early and never based on an old price.
- A price that touches the level between two checks and comes back is missed. The beta
  accepts this. Checking against candle highs and lows would close the gap.
- An alert created at a level already reached fires on the next check.
- Simulated instruments produce simulated alerts, marked `simulated: true` on the alert
  and on its event.
