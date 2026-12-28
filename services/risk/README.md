# risk service

Independent, deterministic risk engine: limits, atomic reservations, mandates, halts and the kill switch.

| | |
|---|---|
| Work package | WP-12 |
| Lane | Trading |
| Contract | [`packages/contracts/openapi/risk.yaml`](../../packages/contracts/openapi/risk.yaml) |
| Database schema | `risk` (own role `svc_risk`; no other service reads or writes it) |
| Tables | risk_policies, mandates, mandate_contracts, account_books, positions, reservations, reservation_fills, risk_decisions, halts, permits, outbox |
| Events it produces | risk.decision/v1, risk.halt/v1 |
| Events it consumes | order.state/v1, trade.fill/v1, market.quality/v1, reconcile.exception/v1 |

## Failure behaviour

Fails closed: if risk cannot decide, the answer is no. Holds its own identity; AI, strategies and plans cannot raise a limit. Cancels stay possible during a halt.

## Status

Built (WP-12): every contract operation. Decision record:
[ADR 0018](../../docs/adr/0018-risk-engine-reservations-and-halts.md).

- **Rules** (`engine.py`): one pure function. Simulated mode, intent hash and expiry, order
  terms, duplicates, order rate, halts, instrument, currency, lot, tick, minimum quantity and
  notional, quote freshness, price collar, unknown orders, order size, position, gross
  exposure, concentration, leverage, daily loss, drawdown, and the mandate of an automated
  order (approval, expiry, scope, time window, capital, loss, leverage).
  A preview also says what the order ties up of the account's own money: everything held and
  ordered, divided by the leverage limit. It is this platform's rule, and it agrees with the
  leverage check; it is not a broker's margin.
- **Budgets inside the exposure limit** (`budgets.py`, V3-11.04,
  [ADR 0069](../../docs/adr/0069-budgets-inside-the-exposure-limit.md)): a policy may give one
  venue, one kind of market, one currency, one strategy version, and the positions that move
  together, a share of `max_gross_exposure` in percent. Left out, a share is 100, the gross
  limit itself. Pending orders count, and an order that only reduces a position is never
  refused by a budget. One that turns it round is held to the strategy's and the group's. What risk cannot place counts against the order: a position whose venue it does not
  know counts in every venue, and an instrument with too little history to compare counts as
  moving with the order's instrument. Two instruments move together when the correlation of
  their daily returns on the days both traded is 0.7 or more, on at least 15 returns. A
  strategy's part of a position comes from the fills of its own orders (`strategy_positions`)
  and is never taken as more than the account holds.
- **Limits** (`limits.py`, `policies.py`): versioned per account, changed with `If-Match`
  (`"0"` for the first version), under platform ceilings.
- **Contracts under a mandate** (`mandates.py`, `expiry.py`,
  [ADR 0080](../../docs/adr/0080-bots-for-futures-and-options.md)): what each mandate holds in
  futures and options, the result of their end, and every open option counted as lost.
- **Mandates** (`mandates.py`): proposed, approved by a second person in an organisation,
  revocable at any time, never live.
- **Kill switch** (`halts.py`, `signing.py`): platform, workspace, account, strategy version
  and bot scopes; signed; one active halt per scope; resume by a person only.
- **Connectors and legal rules** (`permits.py`, [ADR 0049](../../docs/adr/0049-connectors-and-legal-rules-that-end.md)):
  each is in force, suspended or past its end date. One that is not in force refuses new
  exposure; changed only by the operator's command (`python -m aadhi_risk.cli permits`).
- **Decisions and reservations** (`reservations.py`): `reserve`, `confirm`, `unknown`,
  `release`, all under the account's lock; every decision stored and published.
  `confirm` is the last look before an order is sent: the same intent, still in time, no
  halt since, its mandate not withdrawn, ended or outside its hours, and its connector and
  legal rule in force. An order that only reduces the position still goes after its mandate's
  end date, but not once a person withdrew it ([ADR 0055](../../docs/adr/0055-an-ended-permission-still-lets-a-bot-sell.md)).
  Whatever fails gives the reservation back and the order does not go.
- **Trades placed elsewhere** (`external.py`): imported trades arrive as `import.trade/v1`
  and count in the positions limits are checked on; one that cannot be valued is parked and
  stops new exposure in its account until it is counted.
- **Loss limits watched after the trade** (`monitor.py`): a limit reached between orders,
  through a fill or through prices alone, is stored and published once as `risk.limit/v1`,
  and the order manager is told which resting orders would add exposure so that it cancels
  them. Orders that reduce a position are left, and nothing is halted.
- **Losses in a row and prices that jump** (`triggers.py`,
  [ADR 0052](../../docs/adr/0052-pauses-after-losses-in-a-row-and-when-prices-jump.md)): after 5
  losing trades in a row the account adds no exposure for 24 hours, and while an instrument
  moves 4 times more than on a usual day nothing adds exposure to it. Both numbers can be set
  per account, both end by themselves, and neither holds back an order that reduces a position.
- **The audit trail** (`audit.py`) and **the status a person reads** (`status.py`).
- **What it asks others** (`ports.py`): prices, daily candles and instrument terms from the data service,
  the account's equity from the ledger.

**Futures and options** ([ADR 0071](../../docs/adr/0071-contracts-that-end-and-their-price-jumps.md)).
A price that jumps is judged on what the contract is a contract on, never on the contract's
own days: an option moves many times more than its underlying, and a new contract has too
few days to be judged at all. `max_volatility_ratio` therefore reads the underlying's days
and price, at a decision and for resting orders alike. If the contract names no underlying,
or the underlying has too little history or no usable price, an order that adds exposure is
refused with `STALE_DATA`; an order that reduces passes, and no resting order is cancelled
on a guess. A contract's end is kept with its position (`expiry.py`). Once it has passed,
each round of the monitor asks the market data service for the final settlement price
(`listFinalSettlements`) and closes the position at it, once, with a row in
`contract_settlements`. Without a final price, or without an answer, the position stays as
it is. A price of zero is a real final price.

Futures and options have rules of their own (`contracts.py`,
[ADR 0076](../../docs/adr/0076-margin-and-the-largest-loss-of-contracts.md)). A future is
bought with margin and never sold short. An option is bought at its full price, and sold only
against a bought option of the same kind and expiry that the account already holds, so that its
loss has a limit; that limit is held as margin. The checks are `contract_open`,
`contract_positions`, `no_short_future`, `option_sale_covered`, `cover_kept` and
`margin_available`, and `margin_kept` keeps a purchase of shares or coins from spending the
margin. The margin table (`aadhi_sdk.margin`) is assumed. The preview shows the margin and
the largest loss of the order (`contract`) before it is placed. Only a
person or a bot may order one, not an AI idea or a rebalancing (`contract_by_person`), and at generated prices only
([ADR 0078](../../docs/adr/0078-simulated-futures-and-options-are-open.md),
[ADR 0081](../../docs/adr/0081-bots-may-trade-simulated-futures-and-options.md)). When the margin
is no longer covered, the monitor tells the person once (`MARGIN_SHORT`) and closes nothing.

Not built yet: conversion between currencies, short futures, and conduct checks across accounts or against the wider
market (spoofing and manipulation need the order book of a real venue). Conduct checks on
one account's own orders (self-trades, stacked orders and churn) are built.

## Configuration

| Variable | |
|---|---|
| `AADHI_DATABASE_URL` | PostgreSQL as `svc_risk`. Without it every data endpoint answers 503. |
| `AADHI_AUTH_JWKS_URL` | The control service's key set. Without it every endpoint answers 401. |
| `AADHI_CONTROL_URL`, `AADHI_SERVICE_SECRET` | How risk gets its own token for the data service and the ledger, and where its audit records go. Without it they wait in `audit_outbox`. |
| `AADHI_DATA_SERVICE_URL`, `AADHI_LEDGER_URL` | Without either, every decision is a rejection. |
| `AADHI_PASSPORT_URL` | Where decisions are signed. Without it no approval can be recorded, so every decision is a rejection. |
| `AADHI_EVENT_ROUTES` | Where the shared relay delivers `risk.decision/v1` and `risk.halt/v1`. |
| `AADHI_RISK_SIGNING_KEY` or `AADHI_RISK_SIGNING_KEY_FILE` | Ed25519 private key (PEM) that signs halts. |

The service reports ready only when all of these are set and the database answers.

## Run

```
make contracts
uv run python -m aadhi_risk.cli migrate
uv run uvicorn aadhi_risk.main:app --reload --port 8000
uv run pytest services/risk tests/acceptance/AT-06
```

Tests for a service that calls risk use `aadhi_risk.testing.RiskHarness`: the real
application on a throwaway PostgreSQL, with prices and account value set by the test.
