# research service

Strategy SDK and builder, backtester with walk-forward, and VORO opportunity scoring with no-trade decisions.

| | |
|---|---|
| Work package | WP-10, WP-14 |
| Lane | Decisions, Trading |
| Contract | [`packages/contracts/openapi/research.yaml`](../../packages/contracts/openapi/research.yaml) |
| Database schema | `research` (own role `svc_research`; no other service reads or writes it) |
| Tables it will own | strategies, strategy_versions, backtests, candidates, attestations, evaluations, guided_starts |
| Events it produces | opportunity.candidate/v1, validation.attested/v1, decision.abstained/v1, signal.intent/v1, backtest.completed/v1 |
| Events it consumes | market.quote/v1 |

## Failure behaviour

Output is a proposal only. AI output is structured and untrusted and never calculates money. If costs or confidence are unavailable, VORO abstains.

## VORO (WP-10)

`aadhi_research.voro` decides whether a candidate has enough edge left, after every cost,
to be proposed to risk. It proposes or declines; it never approves and has no path to an order.

- **Costs** (`costs.py`): brokerage, exchange and regulatory fees, taxes, stamp duty, spread,
  slippage with market impact, funding, borrow and carry, currency conversion and an
  allowance for an order that has to be sent again, from a versioned fee schedule and the
  quote, for the way in and the way out. The spread is counted once and is not in slippage;
  impact follows the size actually quoted on the side each crossing takes. Each is rounded
  up. A missing input (a size, the borrow fee of a short sale, the conversion price) is
  named and the estimate refused. `cost_coverage` says, for each cost that arises only for
  some trades, whether it arose and why; a cost that does not apply is not a silent zero.
- **Order sizes**: an order that is not a whole number of the venue's lots, is below its
  minimum quantity or value, or sells more than the account holds is `REJECTED` as
  `INELIGIBLE` with `size_breaches`. The lot size and minimums are what the market data
  service lists for the instrument, never what the sender says. A sale has to show the
  holding it sells from (`available_quantity`) or say it is a short sale with its borrow fee.
- **Score** (`engine.py`): `opportunity_score` sets out the net edge after every cost under
  three scenarios of the forecast (adverse, expected, favourable) and one figure: the
  conservative net edge as a share of the position, times confidence, times the share of
  the liquidity limit left unused. It ranks candidates. It is not a forecast of profit and
  never a reason to trade: nothing is proposed for being the best of a poor lot.
- **Verdict** (`engine.py`): net edge is gross edge minus all costs; the conservative net
  edge also takes off a share of the forecast's uncertainty and is held to the policy's
  threshold. Reasons: `COST_EXCEEDS_EDGE`, `LOW_CONFIDENCE`, `STALE_DATA`, `RISK_LIMIT`
  (order too large for the book), `INELIGIBLE`, `EXPIRED`, `INCOMPLETE_EVIDENCE`.
- **Validator** (`validator.py`): shares no code with the engine, redoes the arithmetic and
  attests or rejects the record. A proposal it does not attest is not proposed.
- **Record** (`service.py`): candidate, eligibility, attestation and the proposal or the
  no-trade decision are each signed by the Passport service before VORO answers. If the
  Passport service cannot sign, the answer is an error and a retry continues the same decision.

The simulated venue is priced with `paper-assumed@2`: assumed, deliberately high costs, not
any broker's tariff. A venue's own schedule is added to `ScheduleBook` when that venue is
connected. @2 adds two assumptions to @1 and changes no rate: an allowance of 5% of the cost
of one more crossing for an order that has to be sent again, and a conversion fee of 0.1%
each way when the account settles in another currency. The policy is `voro-policy@3`: the
thresholds of @1, the score and the holding a sale has to show from @2, and the currency the
account settles in, which has to be known. `paper-assumed@1`, the first equity version and
the earlier policies are kept, so a decision made with them is replayed with them and reads
exactly as it was signed.

The account's currency is never the sender's word. VORO asks the ledger (`AADHI_LEDGER_URL`,
`getSettlementCurrency`) for the currency the account was opened in and the rate recorded for
converting into it, and replaces whatever a submission said of either. The record names the
rate used (`fx_rate_id`, `origin`, `as_of`). An account the ledger does not know, or a
currency with no recorded rate, gets no estimate and no proposal; a rate the ledger calls too
old gets no proposal (`STALE_DATA`); and while the ledger does not answer, nothing is decided
or recorded (503 `LEDGER_UNAVAILABLE`).

A candidate for venue `NSE` or `BSE` (shares and ETFs, in INR) is costed from the shared
published schedule in `aadhi_sdk.fees`, the same one cost analysis uses, so both show the
same charges for the same trade. A candidate does not say whether it is held overnight, so
it is costed as a delivery trade bought and sold again, the dearer case, with the
depository charge on the sale as its own line. Slippage is not a published rate and stays
assumed, like the allowance for an order sent again; the recorded version names both parts
(`zerodha-equity@2026-12-23+execution-assumed@2`).
The rates are read from the broker's public page and are not confirmed by the account
owner. The evidence says so in `cost_basis`. A trade the published schedule does not cover
(derivatives, another currency) gets no estimate, never zero. 

VORO calls the Passport service at `AADHI_PASSPORT_URL` with this service's own token, which
it gets from the control service (`AADHI_CONTROL_URL`, `AADHI_SERVICE_SECRET`). If any of the
three is missing it refuses every submission. Only the strategy runtime's token
(`service:research`) may submit. 

With that identity VORO also reads the quote for every candidate from the market data
service (`AADHI_DATA_SERVICE_URL`, default `http://data:8000`) and ignores any quote sent
with the candidate. The quote it used, with the service's source and stale mark, is part of
the recorded candidate, so replay sees the same numbers. A quote the service marks stale
gives `STALE_DATA`; an instrument it does not serve has no quote and gives
`INCOMPLETE_EVIDENCE`; if the service cannot be reached the submission is refused with 503
and nothing is recorded. 

A signal is evaluated once. When a submission names its signal (`source_signal_id`), a
later submission for the same account, strategy version, instrument and side with the same
signal ID is answered with the first one's evidence and `duplicate: true`: one candidate
ID, one decision, one set of Passport events, whatever venue, quote or time the repeat
carries. If the first submission stopped midway, the repeat carries it to its end. A
submission without a signal ID is never compared with another; nothing is guessed from
similar numbers. 

What a decision was based on is frozen before it is made (`voro/snapshot.py`, table `voro_frozen`,
[ADR 0054](../../docs/adr/0054-what-a-decision-was-based-on-is-frozen.md)): the submission with its
served quote and forecast, the tested trades behind that forecast, every value of the policy, the
cost schedule's version and what was missing. The copy is stored by the hash of its content, with
the draft and before anything is signed. `feature_snapshot_id` in the candidate is that hash, so the
Passport signs it. `GET /v1/opportunities/{candidate_id}/snapshot` returns the copy to whoever may
see the opportunity and checks it again each time against its hash, the signed record and its own
trades.

Every input is counted (`voro/intake.py`, table `voro_intake`): once when it arrives, and once
for what became of it: admitted, repeated, a duplicate, or refused with its reason. Admission is
counted in the transaction that stores the candidate. `GET /v1/opportunities/intake` shows the
counts to risk officers, compliance officers and administrators, says whether they add up and
compares them with the stored candidates. Candidates stored by a release that did not count yet
are added when the counts are read. An error while a candidate is being stored is not a refusal:
if it was not stored, the input shows as unfinished. Requests without a valid identity, permission or
idempotency key are turned away before they count as inputs.

With `AADHI_DATABASE_URL` set, candidates, the drafts that let a retry continue, and the
events owed to the bus are kept in PostgreSQL (`voro/pgstore.py`, `migrations/0001_voro.sql`),
every statement scoped to the caller's tenant. Apply the schema with
`uv run python -m aadhi_research.cli migrate`. Without a database, memory is used in
development and tests only; elsewhere VORO refuses submissions and reports not ready.

## Strategies and backtests (WP-14)

`aadhi_research.strategy` and `aadhi_research.backtest`
([ADR 0019](../../docs/adr/0019-strategies-as-data-backtest-realism-and-the-research-gate.md)).

- **Specification** (`strategy/spec.py`): a strategy is typed data, never code. Rule
  strategies (trend, momentum, mean reversion, breakout, custom), grid, regular buying and
  rebalancing. Long only. Floats, unknown fields and unsupported kinds are refused.
- **Builder** (`strategy/templates.py`, `drafter.py`, `describe.py`): templates with their
  editable parameters and their risks, plain language to a draft by fixed patterns, and every
  specification read back in plain language. `POST /v1/strategies/preview` saves nothing.
- **Code view** (`strategy/as_code.py`, [ADR 0059](../../docs/adr/0059-a-strategy-can-be-read-as-code.md)):
  a checked specification written out as code to review. It is never run. The tests run it next to
  the built-in strategy and every order must be the same.
- **Goal** (`strategy/goal.py`, [ADR 0057](../../docs/adr/0057-a-strategy-carries-what-it-is-for.md)):
  the market, the objective, the money and the largest loss are part of the specification, stated
  in a form or read from the words. Where the two differ neither wins. A backtest or a bot that
  goes past them is refused.
- **Registry** (`strategy/service.py`): drafts, immutable hashed versions, suspension.
- **Where a test runs** (`backtest/confined.py`): each backtest and evaluation in a process of its
  own that can only calculate, with limits on time and memory
  ([ADR 0061](../../docs/adr/0061-a-strategy-is-tested-where-nothing-else-is-in-reach.md)).
  `/readyz` says no when that process cannot be made. It needs Linux. Only rules the Passport
  service signed when they were saved are run (`strategy/signing.py`,
  [ADR 0062](../../docs/adr/0062-only-signed-rules-are-tested.md)).
- **Engine** (`backtest/engine.py`): decisions at the close fill on the next bar; spread,
  slippage, volume limits, tick and lot sizes, minimum orders; everything sold at the end.
- **Costs** (`backtest/costs.py`): `in-equity-delivery-v1`, `in-crypto-spot-v1` and
  `sim-conservative-v1`, each stored with the result that used it. `GET /v1/cost-models`.
- **Futures and options** (`strategy/contracts.py`, `backtest/contracts.py`,
  [ADR 0079](../../docs/adr/0079-strategies-that-buy-futures-and-options.md)): with `contracts` in
  the specification a rule strategy buys the future, a call or a put on the instrument its rules
  read. The prices come from the formula of the simulated exchange, the costs from
  `sim-futures-v1` or `sim-options-v1`. Bought only and paid in full.
- **Walk-forward and gate** (`backtest/runner.py`, `gate.py`): parameters chosen on training
  windows only; out-of-sample result, buy-and-hold baseline, doubled-cost stress run, 90%
  range; a verdict that only `PASSES_RESEARCH_GATE` when every check holds.
- **Figures and trades** (`backtest/metrics.py`): everything after costs. Sharpe, Sortino,
  volatility, drawdown, profit factor, turnover, cost burden, excess over buy and hold, and a
  rough capacity estimate from the largest share of a bar's volume that was taken. Each
  completed trade (a sale matched with the oldest units held) is kept with its return before
  and after costs, its walk-forward step and whether it was out of sample; `GET
  /v1/backtests/{id}/trades` serves them. `BacktestService.trade_evidence` gives code inside
  this service the trades of the newest walk-forward run that passed the gate, or nothing.
- **Splits and bonus issues** (`backtest/data.py`): backtests and locked evaluations read
  history restated in today's shares (`adjustment=SPLITS` at the data service), so a split is
  not read as a fall in price. A run records `price_adjustment` and the corporate actions
  applied; their hash is part of the dataset hash when there are any, so a share without
  corporate actions keeps the fingerprint it had. Engine version 1.2.0. An answer that does
  not clearly say it is adjusted fails the run.
- **Approval** (`strategy/service.py`): `POST /v1/strategy-versions/{id}/decision` approves or
  rejects one version, named by its hash, once. In an organisation the reviewer is a risk
  officer or workspace administrator who did not write the version. A personal workspace has
  one person, who reviews their own version; the record then says `independent: false`. A
  changed strategy is a new version without a review. The approved version in force is the
  strategy's `current_version_id`, and `POST /v1/strategies/{id}/rollback` moves it to another
  approved version only. An approval cannot be withdrawn; to stop a strategy, suspend it. The
  author of any version with the same hash counts as an author. Bots start and keep running only on an approved version: see the
  order manager's README.
- **Version comparison** (`strategy/compare.py`): `GET
  /v1/strategies/{id}/versions/compare` lists the specification values that differ between
  two versions, shows each version's newest successful backtest (a walk-forward one when
  there is any) and locked evaluation, says whether the two tests are comparable, and gives
  review cues by fixed rules (a removed or widened stop, more tuning, an untested version,
  no out-of-sample test, no held-out evaluation). No model is involved and no cue says one
  version is better.
- **Locked evaluations** (`backtest/evaluation.py`, `migrations/0006_evaluations.sql`): a plan
  (version, held-out period, baseline, deciding figure, least days) is registered and hashed
  before its single run. The period must be data no backtest of the strategy has read, and is
  locked against later backtests. Instruments, capital and cost model come from the version's
  newest successful backtest. Nothing is tuned. Fixed criteria (`evaluation-rules@1`) give
  `FAILED` or `AWAITING_SIGN_OFF`; nothing becomes `PASSED` without a second person, which is
  phase 2. Every evaluation is kept and counted, also the failed ones. The plan is locked by
  its hash and the registering person; a cryptographic signature through the Passport is not
  built yet.
- **Jobs** (`backtest/service.py`): 202 then run; three waiting per tenant; every attempt
  kept and counted; `backtest.completed/v1` on finish. Prices come from the data service
  named by `AADHI_DATA_SERVICE_URL`, with the caller's token.
- **Monitoring runs** (`BacktestService.monitor`): code inside this service can repeat a
  finished backtest on the newest prices, with the same version, instruments, mode, folds,
  seed, cost model and length of period, to see whether its result still holds. Nobody is
  signed in then, so prices are read with the service's own token (`AADHI_CONTROL_URL`,
  `AADHI_SERVICE_SECRET`); without that identity it refuses. A monitoring run is not a
  backtest record: it is stored nowhere, publishes no event, is not counted as an attempt,
  validates no version and is no evidence for an approval. It never reads locked held-out
  data, and it refuses when the price history stopped more than a week before the newest
  candle. There is no HTTP operation for it.

- **Storage** (`strategy/pgstore.py`, `migrations/0003_strategy_backtest.sql`): strategies,
  versions, backtests, curves and idempotency keys in PostgreSQL under row-level security,
  on the same connection pool as VORO. A finished backtest and its event are written in one
  transaction, and the outbox relay delivers the event. Without a database, memory is used
  in development and tests; anywhere else the service is not ready and refuses the work. A
  run cut off by a restart is closed as `FAILED` after 30 minutes, so it stops counting
  against the tenant.

Open: promotion and evaluations (Phase 2 operations). VORO's fee schedule and the
backtest cost models are separate for now and should become one when the TCA service exists.

## Status

All beta operations of the contract are served. `make conformance` shows the Phase 2
operations still to build.

## Prices that are not for sharing

Some providers let us use their prices but not show them, or anything worked out from them,
to third parties (CoinDCX is one). The market data service says which, with a `price_source`
(provider, venue, data_source, sharing) on what it serves. One rule, `aadhi_sdk.sharing`,
reads a record and words the line its copies must carry:

    Contains figures derived from CoinDCX prices. Not for sharing.

It fails closed: a source is open only if it says so or is generated or the user's own
history. A restricted source without a usable name gives "exchange prices".

When VORO prices a candidate against the market data service and the quote is not open to
share, it asks that service whose price it is and writes `price_sources` and `sharing_notice`
into the candidate, inside what is hashed and signed. What a submitter says about the source
is replaced. If the source cannot be learned, no record is made. A candidate on open prices
has neither field, so earlier records replay to the same hash. `sharing_notice` is also on
the evidence answer.

## Run

```
make contracts
uv run uvicorn aadhi_research.main:app --reload --port 8000
uv run pytest services/research
```

## Learning from what trades cost, and the calibration registry

Cost analysis delivers its results to `POST /internal/v1/cost-observations`
(`tca.calculated/v1`, `tca.revised/v1`; add the route to `AADHI_EVENT_ROUTES` of the cost
analysis service). For each executed order VORO keeps what the trade cost beside what its
cost model expects for the same trade, with no account, order or person
(`voro/learning.py`). Fees that were themselves estimated from a schedule are not counted as
actual fees. A simulated fill is compared with the paper venue's model.

A researcher, risk officer or administrator asks for a calibration over a window with
`POST /v1/cost-calibrations`. It is registered with the next version number of its venue,
instrument class and currency, the average error with its 90 % range, the measured slippage,
the fill rate and a drift verdict from the fixed rule `cost-drift@1` (at least 30 orders, a
range that excludes zero, and an average of one basis point or more). A risk officer or the
administrator approves or rejects it once; a service never can.

A calibration is evidence. It never changes a rate: VORO prices with the schedules in
`voro/costs.py` and `aadhi_sdk.fees`, and new rates are a new schedule version in code,
reviewed and released like any other change. The registry serves totals and averages only.

## Market regimes and correlations

`GET /v1/market-context?instrument_ids=a,b&interval=1h&bars=120` describes up to eight
instruments from their latest closed bars (`voro/context.py`, rules `market-context@2`):

- per instrument, the trend (UP, DOWN or SIDEWAYS, from the average return and its 90 %
  range) and the volatility regime (recent volatility over the window's);
- per pair, the correlation of returns over the bars both have at the same times, its 90 %
  range, and its decay: the earlier half against the recent half, flagged DRIFT when the
  two differ by more than chance allows.
- per instrument, indicators at the latest bar (SMA 20, EMA 20, RSI 14, ROC 10 and the
  Bollinger bands of 20 bars), from the same library strategies use;
- events: corporate actions and headlines as the market data service serves them, each
  with its source, origin and the time it was seen, and whether it falls inside the bars
  used. Events never enter a figure. Headlines read more than 24 hours ago, or without a
  named source, are held back, and `event_feeds` says which feed gave nothing and why. An
  event feed that does not answer does not stop the figures.

Every answer carries the rule version and, per instrument, the data source and a hash of
exactly the bars used. A pair is blocked, with the reason and no figure, when a feed is
stale, the two come from different kinds of source, or fewer than 80 % of their bars line
up in time. Missing bars are left out, never filled in. Prices are read with the caller's
own token, so the market data service applies the caller's entitlements.

It describes the past. It is not a forecast, and VORO's decisions do not read it.

## Governed model changes

VORO prices with the cost schedule versions released in code (`voro/costs.py`). Releasing a
version does not make VORO use it. A version starts pricing a venue only through
`voro/releases.py` (rules `model-change@1`), each step a person's act, signed by the
Passport service into the change's own record before it takes effect:

1. `POST /v1/model-changes` proposes it on an approved calibration. Both versions are
   compared on executed orders from after the calibration's window, which it never saw.
   Fewer than 30 such orders with recorded costs, or a new version that is not closer to
   what they cost, and the proposal is refused.
2. `POST /v1/model-changes/{id}/transitions` with `PROMOTE` and a share of 1 to 50 percent
   starts the canary. It needs a second person. That share of candidates, fixed by each
   candidate's request key, is priced with the new version; the version used is on every
   candidate (`assumptions_id`).
3. `COMPLETE`, at the earliest 24 hours later, prices every candidate with it.
4. `ROLL_BACK` works at once, by one person, and returns pricing to the version before.
   `REJECT` closes a proposal.

No service can take a step and nothing is promoted on a timer or a measurement. If the
registry cannot answer, or names a version this build does not hold, VORO prices nothing.
Only the cost schedule is governed this way so far; forecasts come from stored backtest
trades and have no version to promote.

## Arbitrage estimate

`POST /v1/arbitrage/estimates` answers one question about the quotes served now: buying
one instrument and selling another at once, what is left after costs, for how much of the
size asked, and how often has a leg like each fallen short (`voro/arbitrage.py`, rules
`arbitrage-estimate@1`). It is an estimate only. It places and reserves nothing, and the
arbitrage bot that would act on it is not built.

- Size: the quantity asked, cut to the size at the touch on each side and to the cash and
  holding the caller states. Balances are the caller's statement and the answer says so.
- Edge and costs: the gap between the two mid prices, less each leg's one-way costs from
  the same schedules VORO prices with. A leg is costed at its own market's schedule when
  there is one, a simulated instrument at the simulated venue's, otherwise not at all.
- Failed leg: the share of the workspace's own executed orders on the leg's venue,
  instrument class and currency over the last 30 days that filled short, with a 90 %
  range. Fewer than 30 orders give no figure. The chance that either leg falls short
  treats the legs as independent and says so.

Nothing is estimated from a stale or incomplete quote, across currencies, or without a fee
schedule; the answer then carries the reason and no figures. Quotes are read with the
caller's own token.

## Signals from running strategies

The bot runtime sends what a running strategy decided at the close of a candle to
`POST /internal/v1/signals` (caller `service:oms`): account, strategy version, instrument,
venue, side, size, candle time and expiry. It sends no forecast and no confidence, and a
request that tries to is refused.

VORO takes the forecast from the strategy version's newest walk-forward run that passed
the research gate (`BacktestService.trade_evidence`), using only its out-of-sample trades
for the instrument and side (`voro/forecast.py`, rules `backtest-evidence@1`): the average
move before costs, its range over 2,000 seeded resamples, the median holding time, and as
confidence the lower end of the 90 % range of the share of trades that made money after
costs. The run's ID is the candidate's `calibration_ref`. Without such a run, a complete
trade list and at least 30 such trades, the answer is 422 `NO_TESTED_FORECAST` and nothing
is kept. Eligibility comes from the instrument master. Everything else is VORO's usual
path: the served quote, costs, the decision, the Passport record, and one candidate per
signal.

The answer is shown on the Opportunities screen. It never places, changes or cancels an
order; bots keep to the bot-rules route. What a backtest showed is not a promise.

## Guided start

`POST /v1/guided-start/plans` takes an amount and the loss a person accepts, and optionally
one market (`guided/`, rules `guided-start@5`,
[ADR 0047](../../docs/adr/0047-guided-start-by-fixed-rules.md),
[ADR 0056](../../docs/adr/0056-a-guided-start-counts-how-many-strategies-it-tried.md) and
[ADR 0074](../../docs/adr/0074-a-guided-strategy-trades-every-coin-together.md) and
[ADR 0077](../../docs/adr/0077-the-guided-strategies-take-their-numbers-from-conventions.md), and
[ADR 0053](../../docs/adr/0053-a-guided-start-on-a-real-exchanges-prices.md) for the few who have
a real exchange's prices). It answers at once with the
limits and the candidates, and tests them afterwards; `GET /v1/guided-start/plans/{id}`
shows the state and, once every test has run, the outcome.

- **Limits**: the accepted loss in money. A stop of 20 percent on every position, and a share
  of the money in holdings at once (`in_use_pct`) such that all of them sold at their stops lose
  half of it; the other half is the mandate's limit on closed losses. An aim, never a guarantee,
  and the answer says so.
- **Candidates**: the channel breakout and the long trend from the templates, both sized by how
  much a price moves and with numbers from published conventions, with only the stop and the share in use changed. Each trades BTC, ETH, SOL
  and XRP in rupees together, and separately the broad market ETF of the simulated venue, as far
  as the caller may see them. Each gets one walk-forward test with the person's amount, and
  carries about the largest order its bot asks for (`largest_order`).
- **How many were tried** counts: the low end of a candidate's likely results is moved out to
  where one in twenty times the number tried falls, and must still be above zero. A plan made
  under an earlier version is checked by the rules it was made with.
- **Outcome**: `SUGGESTED` names the candidate that passed the research gate and that, fell no
  further in its test than the person accepts, and fell least. Returns are never compared.
  `NONE_SUITABLE` is the answer otherwise, with every candidate and failed check shown, and
  the tested candidate that fell least named for a practice run the person may choose.
- It approves no version, proposes no mandate and creates no bot. The clients lead the
  person through those steps with the existing operations.

### Autopilot

`POST …/plans/{id}/autopilot` lets a finished plan run by itself for the plan's 30 days
([ADR 0051](../../docs/adr/0051-a-guided-start-runs-by-itself.md)); `…/autopilot/off` ends it
for good. `guided/autopilot.py` decides and `guided/worker.py` looks every five minutes for
plans that are due.

- Once a day the plan's own backtests are repeated on newer prices
  (`BacktestService.monitor`) with the service's identity. The repeat is kept on the plan only.
- The rules name one strategy version whose bot may buy, or none. It keeps its place while it
  passes. Without a completed check for three days the name lapses.
- The order manager reads the name at `GET /internal/v1/guided-start/plans/{id}/selection`.
  This service approves nothing, creates no bot and has no way to an order.
- Migration `0009_guided_autopilot.sql` adds when a plan is due and the worker's right to
  read that, and nothing else, across tenants.

A passed test is not a forecast, and a suggested strategy can lose money.
