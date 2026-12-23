# 0021. Cost analysis estimates charges from a labelled schedule, and leaves out what it cannot measure

Status: Accepted, 23 December 2026

## Context

Version 3.0 section 28.2 asks for implementation shortfall with explicit units, partial and
zero fills kept, forecasts kept apart from observations and reconciled costs, comparison of
like with like only, and no invented precision. The first thing a user does is upload a
Zerodha tradebook, which lists executions with no order behind them, no charges and no
market prices. The data service serves no price for a real exchange symbol without a
licence (ADR 0015). The owner has not confirmed any broker or exchange fee rate.

## Decision

- **Two subjects.** A paper order is analysed with the full shortfall formula: intended
  quantity from the order, fills and recorded fees from the order manager, benchmark from
  the data service. The rows of one imported broker order are analysed as fills only:
  turnover, average price and charges, and no shortfall.
- **Sign and units.** A positive cost is adverse for buys and for sells. Amounts are in the
  instrument's quote currency; basis points are of intended quantity times benchmark times
  multiplier. Spread is not a separate component of shortfall: it is inside the fill price.
- **The benchmark** is the last traded price in the last complete one-minute candle before
  the order was created (`ARRIVAL_LAST`). For an unfilled part, the horizon ends when the
  order was cancelled or expired and its price is found the same way.
- **Absent, never estimated.** Without a benchmark there is no slippage and no shortfall.
  Without a horizon price a partly filled order has no opportunity cost and no shortfall.
  Each missing figure is listed in `absences` with its reason, and averages leave it out and
  say how many orders they cover.
- **Charges a source does not carry are estimated from a versioned fee schedule**, and say
  so: `cost_source: SCHEDULE_ESTIMATE`, the schedule's version, its basis (`SOURCED` from a
  named public page on a named date, or `ASSUMED`), and a sentence that the rates are not
  confirmed by the account owner and that the contract note is the authority. The first
  schedule is Zerodha's published equity rates as read on 23 December 2026. A version is
  never edited. Where no schedule applies, explicit costs are absent, not zero.
- **Intraday or delivery is inferred** from buying and selling the same instrument on the
  same trading day, because the tradebook does not say. The inference is stated with every
  figure it affects.
- **Every order that reached a venue is counted**, filled or not. Orders refused by risk or
  by the venue are not analysed.
- **Analyses are a history.** A recalculation that differs is a new row that supersedes the
  old one and is announced as `tca.revised/v1`. PostgreSQL refuses any other change.
- **Events that cannot be analysed yet wait** and are tried again with the next delivery
  for their account, because the relay delivers an event once.
- **No best-execution statement.** The service has no quotes at the time of a trade, so it
  says nothing about whether a better price was available, and the summary says that.

## Consequences

- Imported accounts show estimated charges from day one, clearly marked; they become
  recorded charges only when contract notes can be imported.
- Paper orders in real NSE and BSE symbols have no shortfall until prices are licensed.
- Estimates on old trades use today's rates. Dated schedule versions are a later change.
- Every analysis today is `EXECUTION_OBSERVED`. Pre-trade estimates, reconciled costs, the
  calibration registry and minimum cohort sizes are not built.
