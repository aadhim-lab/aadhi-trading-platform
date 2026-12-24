# 0040. Split-adjusted price history is a view, asked for by name

Status: Accepted, 24 December 2026

## Context

Version 3.0 asks that a corporate action adjusts price history and positions consistently
(section 7, acceptance scenario AT-03.04). Record 0029 gave every split and bonus issue an
exact factor and had the ledger apply it to holdings; prices were left alone. Backtests,
evaluations and bots read candles from the data service and store a hash over exactly the
candles they read, so changing what the service answers by default would break every
earlier result.

## Decision

1. `getCandles` and `getCandleSeries` answer the price as traded unless told otherwise.
   Without the new parameter the candles, their order and the paging are what they were.
2. `adjustment=SPLITS` restates every candle before an ex-date in today's shares: prices
   divided by, and volume multiplied by, the product of the factors of the splits and bonus
   issues after it. The factor is the fraction on the corporate action record, the one the
   ledger applies to the shares held. Restated prices are rounded half-even to two more
   decimal places than the tick. Dividends are not applied.
3. The answer says which view it is (`adjustment`) and, for the adjusted view, what it was
   built on (`adjusted_as_of`: the action IDs and a SHA-256 over their IDs, ex-dates and
   factors). A stored result can so record its basis and see later that it changed.
4. Only actions whose ex-date has been reached, by the data service's clock in the
   instrument's calendar, are applied and named. An action recorded for a future ex-date
   changes nothing until that day, so the adjusted series always ends at the price that
   trades now; on the ex-date the basis and its hash change. The actions used are the simulated schedule and, for an imported record, the splits the
   caller's own workspace recorded. Another workspace's records never reach the answer.
5. Nothing is stored or rewritten. The adjusted view is computed from the raw page on each
   request.
6. The simulated market gets one share with a history of share changes, `SIMRETAIL`: a
   two-for-one split on 15 July 2024 and a one-for-two bonus issue on 15 September 2025.
   The generator writes its series in today's shares; the feed serves history before each
   ex-date as it would have traded, on the tick and in whole lots. It is a new instrument,
   so no earlier result read it. Every other simulated series is served exactly as
   generated, which a test holds.

This replaces one consequence of record 0029 ("simulated prices do not drop on a simulated
ex-date") for instruments with a scheduled split or bonus issue. It still holds for
dividends.

## Consequences

- A strategy that reads raw prices sees a 50% overnight fall in `SIMRETAIL` in July 2024.
  That is what raw prices look like. A run that wants the adjusted view must ask for it and
  should record `adjusted_as_of` beside its dataset hash; the strategy thread will do that
  as a new engine version.
- No instrument in the beta has both a holding from before a split and a price history:
  imported shares have no prices, and nobody could hold a simulated share before its
  simulated split. The two halves meet at the factor on the record, and the acceptance test
  says so. A future split of a simulated share that people hold would also need open
  orders, limits and mandates restated, and is not scheduled.
- Quotes need no adjusted view: a quote is always in today's shares.
