# 0019. Strategies as data, backtest realism and the research gate

Status: Accepted, 23 December 2026

## Context

Version 3.0 sections 8 and 25 ask for a no-code and plain-language strategy builder,
reproducible backtests with realistic costs, walk-forward and out-of-sample tests, and a
gate that refuses to promote a strategy when the evidence is uncertain or a simple baseline
is stronger. The owner wants strategies that are profitable and has been told that profit
cannot be guaranteed; what the platform can do is refuse to call something good that is not.
The usual failures of strategy builders are well known: fills at prices nobody could have
had, costs left out, parameters tuned on the same data that then "proves" them, and results
that cannot be reproduced. The owner handed the technical decisions to the build.

## Decision

**A strategy is a typed specification, never code**
- `aadhi_research.strategy.spec` is the only form a strategy takes. Fixed, reviewed code in
  `strategy.builtin` interprets it. Nothing a user or a model writes is executed, so a
  strategy has no path to the network, a credential or an order. Unknown fields, floats,
  deep rule trees and unsupported kinds are refused with the path of each problem.
- The beta runs rule strategies (trend following, momentum, mean reversion, breakout, custom
  rules), grid, regular buying (DCA) and rebalancing. All are long only, without borrowing.
  Other kinds in the catalogue are refused until they are built.
- Plain language is drafted by a fixed set of patterns (`rules-drafter@1`), not by a
  language model. The draft is a proposal: it passes the same checks, is read back in plain
  language, and the parts of the text that were ignored are listed. A model-backed drafter
  can replace it behind the same checks.
- A version is immutable and identified by the hash of its specification
  (`aadhi_sdk.canonical`). A new version returns the strategy to `DRAFT`.

**Backtests err against the strategy**
- A decision made at the close of a bar fills at the earliest on the next bar. Market orders
  pay half the spread and slippage, more for a larger share of the bar's volume, and take at
  most a set share of that volume. Stops fill at the worse of the stop and the open. Limit
  orders fill only when the market trades through them. Buys are cut to cash after costs.
  Every position is sold at the end, with costs.
- Costs come from versioned models (`backtest.costs`). A version is never edited. The model
  and its hash are stored with each result. Published charge lists are named with the date
  they were checked; where a simplification was needed it overstates the cost.
- All arithmetic is exact decimal in one fixed context. A run has a fingerprint over the
  specification, the data, the settings, the cost model and the engine version.

**Evidence, not returns**
- Walk-forward: tunable values are chosen on the training window only and run once on the
  window that follows. Out-of-sample results are those test windows chained together.
- Every result carries the same period's buy-and-hold result (same costs, same fills), the
  result with all costs doubled, and a 90% range from resampling daily results with a
  recorded seed.
- A locked held-out period, once named for a strategy, is never read by any later backtest
  of it. It can be made longer, never shorter.
- The gate (`research-gate@1`) passes a result only if, out of sample and after costs, it
  beats cash, beats buy and hold on return or on risk-adjusted return, stays profitable with
  costs doubled, keeps its lower range above zero, has at least 30 fills and 60 bars, and
  keeps at least a quarter of its in-sample rate of return. A single run can never pass.
  Passing moves a draft to `VALIDATED`, meaning "worth paper trading", nothing more.
- Every attempt is kept and counted on later attempts of the same strategy.

**Operation**
- A backtest is a job: accepted with 202, run afterwards on two worker threads, at most three
  waiting per tenant, with a ceiling on the work one job may ask for.
- The research service owns no prices. It reads them from the data service with the
  caller's token and fails closed when the data service does not answer.

## Consequences

- Most strategies will be told they do not pass. That is the intended result of an honest
  test and it is said in plain words with the reasons.
- Intraday tax treatment, short selling, derivatives, corporate actions and portfolio-level
  margin are not modelled; a strategy that needs them cannot be expressed yet.
- The gate's thresholds are a fixed first version, not a calibrated one. Changing them means
  a new gate version, and results name the version that judged them.
- Strategies and backtests are kept in PostgreSQL. A backtest runs inside the service
  process, so a restart cuts a running one off; it is closed as failed after 30 minutes and
  has to be started again.
