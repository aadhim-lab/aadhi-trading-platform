# oms service

Order manager with the full order lifecycle against the paper venue, and the server-side bot runtime.

| | |
|---|---|
| Work package | WP-13, WP-15, WP-16 |
| Lane | Trading |
| Contract | [`packages/contracts/openapi/oms.yaml`](../../packages/contracts/openapi/oms.yaml) |
| Database schema | `oms` (own role `svc_oms`; no other service reads or writes it) |
| Tables it owns | orders, fills, follow_ups, outbox, bots, bot_runs |
| Events it produces | order.state/v1, trade.fill/v1, bot.state/v1 |
| Events it consumes | signal.intent/v1, risk.halt/v1, market.quote/v1 |

## Failure behaviour

Every intent passes risk before the paper venue. An ambiguous submission becomes UNKNOWN and is reconciled, never resent. Bots run on the server whether or not any app is open.

## Status

Rebalancing proposals are built too (`rebalance/`, `proposeRebalance`): the orders that would
bring an account to target weights inside an approved mandate. A proposal places nothing.

Orders are built (WP-13, ADR 0024): preview, submit, list, get, cancel and replace, with the
whole lifecycle against the simulated venue. Bots are built (WP-15, WP-16, ADR 0025): create,
list, get, start, pause, resume and stop, for trend, momentum, mean reversion, breakout,
custom rules, grid, DCA and rebalancing strategy versions, all in simulation.

- `orders/core.py` is the order logic, `orders/api.py` the endpoints, `orders/worker.py` the
  background pass (venue matching, unknown orders, halts, loss limits, follow-ups), `orders/ports.py` the
  calls to risk, the Passport and the data service.
- `aadhi_oms.testing.OmsHarness` runs the order manager, the risk service and the Passport
  together for tests. `tests/acceptance/AT-05` and `AT-06` use it.

## Bots

A bot runs one immutable strategy version from the research service on the server, candle by
candle, whether or not any app is open.

- `bots/core.py` is the runtime: one pass per bot (`tick`), creation and the controls.
  `bots/book.py` is the bot's own book, `bots/schedule.py` says when a bot looks at the
  market, `bots/worker.py` finds the bots that are due, `bots/ports.py` reads strategy
  versions and candles, `bots/api.py` is the endpoints.
- **One way to the venue.** A bot's order is created and processed by the order manager
  (`Oms.create` with an `Origin`, then `Oms.process`). It passes the risk service and its
  mandate like an order placed by hand, and has its own signed record. The record starts with
  a `bot-rules@1` candidate that carries no forecast, edge or confidence, because a rule bot
  has none and none is invented.
- **Once per candle.** A bot decides on each closed candle once. The plan, with the order and
  record IDs, is stored before anything is ordered; a pass cut off half way is finished from
  the stored plan and never decided again.
- **Its own book.** A bot is given a capital. It sizes on that alone, so it cannot spend more
  than it was given or sell what it did not buy, whatever else the account holds. Its
  realised result is after every cost charged on its fills.
- **Less, never more.** If risk, the research service, the prices or the Passport do not
  answer, the bot decides nothing and says so once. A halt, a suspended strategy or a mandate
  that risk refuses moves it to `HALTED`; it comes back only when a person resumes it, and
  not while a halt stands. Three failed passes move it to `ERROR`. A candle that is too old
  or still forming is never acted on. Each of these is recorded with `alert: true` and
  published as `bot.state/v1`.
- **Only approved versions.** `start` and `resume` are refused unless the strategy version
  has an approval for exactly the specification it holds, and the refusal says what to do.
  Every pass checks again, also one that would only idle, and before a stored plan is sent.
  A bot whose version has no valid approval, or whose strategy was suspended, halts, sends
  nothing and cancels its resting orders. A cancel that fails is asked for again each time
  the scheduler visits the halted or stopped bot, until no order is left. A bot can be
  created on an unapproved version; it does not start by itself.
- **Splits and bonus issues.** A bot reads its history restated in the shares that trade
  today (`adjustment=SPLITS`), so a split is not read as a fall, and sizes and prices its
  orders on the newest close of that history. As a guard it holds that close against the
  live quote; if they are more than a factor of 1.4 apart, as when a split shows in one and
  not in the other, it decides nothing and halts. The bot remembers which corporate actions
  its history was restated for. If they change while it holds the instrument or has orders
  in it, its own record is in the old shares: it halts, cancels its resting orders and says
  that a new bot must be set up. This is checked on every pass, before a stored plan is
  sent and while the market is closed; a stored plan from before the change is dropped. A
  bot that holds nothing carries on in the new shares.
- **Telling research.** After a pass has finished and is stored, the runtime tells the
  research service what the rules decided (`POST /internal/v1/signals`), so that a person can
  see it under Opportunities when the strategy version has a tested forecast. The message
  carries no forecast, confidence or price. The bot does not wait for the answer, does not
  read it and is not affected when it fails; a version without a tested forecast is not asked
  about again for an hour. Nothing comes back into the order path.
- **Stop** cancels the bot's resting orders and keeps what it holds. Nothing is sold for the
  user without a rule asking for it.
- `MARKET_HOURS` is the regular NSE and BSE cash session, Monday to Friday. Exchange holidays
  are not known to the schedule; on a holiday there is no new candle, so nothing is decided.

No bot result is a forecast. A strategy that passed its backtest can still lose money.

## Configuration

| Variable | Meaning |
|---|---|
| `AADHI_DATABASE_URL` (or `_FILE`) | PostgreSQL as `svc_oms`. Without it every endpoint answers 503. |
| `AADHI_AUTH_JWKS_URL` | The control service's key set. Without it every endpoint answers 401. |
| `AADHI_CONTROL_URL`, `AADHI_SERVICE_SECRET` | How the order manager gets its own service token. |
| `AADHI_RISK_URL`, `AADHI_PASSPORT_URL`, `AADHI_DATA_SERVICE_URL` | Without any one of them every order is refused. |
| `AADHI_RESEARCH_URL`, `AADHI_DATA_SERVICE_URL` | Strategy versions and candles for bots. Without either no bot can be created and no bot decides. |
| `AADHI_EVENT_ROUTES` | Where the shared relay delivers `order.state/v1`, `trade.fill/v1` and `bot.state/v1`. |

Tables are in `migrations/`; apply them with `python -m aadhi_sdk.db migrate oms` or the
deployment's migrate step.

## Run

```
make contracts
uv run uvicorn aadhi_oms.main:app --reload --port 8000
uv run pytest services/oms
```
