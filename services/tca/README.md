# tca service

Transaction cost analysis: what each imported broker order and each paper order cost.

| | |
|---|---|
| Work package | WP-08 |
| Lane | Money |
| Contract | [`packages/contracts/openapi/tca.yaml`](../../packages/contracts/openapi/tca.yaml) |
| Database schema | `tca` (own role `svc_tca`; no other service reads or writes it) |
| Tables | inbox, waiting, executions, orders, analyses, event_sequences, outbox |
| Events it produces | tca.calculated/v1, tca.revised/v1 |
| Events it consumes | import.trade/v1, import.applied/v1, trade.fill/v1, order.state/v1 |
| Decision record | [ADR 0021](../../docs/adr/0021-cost-analysis-estimates-and-absences.md) |

## What it does

Events are delivered to `POST /internal/v1/tca/events` by the service that owns each topic
(the outbox relay's direct delivery). Delivery is idempotent by event ID. The tenant comes
from the caller's token.

**Paper orders.** The order gives the intended quantity; its fills give the executed
quantity, price and recorded fees; the data service gives the benchmark. The result is the
implementation shortfall of Version 3.0 section 28.2 (`shortfall.py`), in the quote
currency and in basis points. A positive figure is adverse, for buys and for sells.

    arrival slippage  = s * q * (P - B) * m        filled part
    opportunity cost  = s * (Q - q) * (H - B) * m  unfilled part
    shortfall         = slippage + opportunity cost + explicit costs
    shortfall in bps  = shortfall / (Q * B * m) * 10,000

`B` is the last traded price in the last complete minute before the order was created.
`H` is the same for the moment the order was cancelled or expired. An order that filled
nothing is analysed like any other and stays in every count and average. Orders refused by
risk or by the venue never reached the market and are not analysed.

**Imported trades.** A tradebook lists executions, not orders, and carries no charges. The
rows of one broker order are one subject, found by the ID of any of its trades. No
shortfall is reported, because neither the intention nor the market at the time is known.
Charges are estimated from a fee schedule (`schedules.py`) and labelled
`cost_source: SCHEDULE_ESTIMATE` with the schedule's version, basis and source.

**Summary.** Orders are grouped only with orders of the same venue, instrument class, side,
product, currency and size band. Currencies are never added together.

## What is assumed, and said so in every response

- **The fee schedule is unconfirmed.** `zerodha-equity@2026-12-23` holds Zerodha's equity
  delivery and intraday rates as read from https://zerodha.com/charges on 23 December 2026.
  Its basis is `SOURCED`: taken from a public page, not confirmed by the account owner. The
  contract note is the authority. One version is applied to trades of any date, so charges
  on older trades are estimated at these rates. New rates are a new version; a version is
  never edited.
- **Intraday or delivery is inferred.** Quantity bought and sold in the same instrument on
  the same trading day (Mumbai time for NSE and BSE) is treated as intraday, the rest as
  delivery. The file does not say which product was used.
- **One depository charge per security per day** is put on the first sell order of a day
  that sells from holdings.
- A contract note rounds some taxes on the day's total, so a single order's estimate can
  differ from its share of the note by about a rupee.

Only NSE and BSE shares and ETFs have a schedule. Anything else imported has
`cost_source: NONE` and its explicit costs are absent, not zero.

## Figures that may not be passed on

An analysis of an instrument whose price provider forbids passing on its prices (data source
`EXCHANGE_PUBLIC_INTERNAL`; CoinDCX is the first) carries `price_source` and
`sharing_notice`: "Contains figures derived from CoinDCX prices. Not for sharing." A summary
that includes such an analysis carries the same line and lists the providers in
`price_sources`. The wording comes from `aadhi_sdk.sharing`.

## Failure behaviour

- A figure that cannot be calculated is absent with a reason (`absences`), and so is
  everything built on it. A missing benchmark is never estimated. Real NSE and BSE symbols
  have no licensed prices (ADR 0015), so paper orders in them have no shortfall.
- An event that cannot be analysed yet (an instrument the list does not have, a correction
  of a trade not received, fees in a currency other than the price) is kept in `waiting`,
  counted as `skipped`, and tried again with the next events of its account.
- Nothing is edited. A recalculation that differs is stored beside the old analysis and
  supersedes it (`tca.revised/v1`, `supersedes_tca_id`). The database refuses any other
  change to `analyses`.
- With no database configured in production the service refuses every request and is not
  ready.
- Nothing here says whether an execution was the best available, and the summary says so.

## Not built yet

Pre-trade estimates and reconciled post-trade costs (every analysis is
`EXECUTION_OBSERVED`); importing contract notes, which would replace the estimates;
schedules for derivatives, other brokers and crypto venues; conversion between currencies;
the calibration registry (V3-28.11); minimum cohort sizes (AT-22.06). If a correction moves
a trade to another day, side or broker order, the old analysis is retired and a new subject
starts; no event announces the retirement.

## Settings

| Variable | Meaning |
|---|---|
| `AADHI_DATABASE_URL` | PostgreSQL URL for role `svc_tca`. Required in production. A secret: on the server it is the file named by `AADHI_DATABASE_URL_FILE`. |
| `AADHI_DATA_SERVICE_URL` | Base URL of the data service. Default `http://data:8000`. |
| `AADHI_EVENT_ROUTES` | Where the outbox relay delivers this service's events (ADR 0023). Without it, or without service credentials, events stay in the outbox. |
| `AADHI_AUTH_JWKS_URL` | Where token signing keys are read from. |

## Run

```
make contracts
uv run uvicorn aadhi_tca.main:app --reload --port 8000
uv run pytest services/tca tests/acceptance/AT-22
```
