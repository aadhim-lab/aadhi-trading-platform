# 0086. A grid can be suggested from past bars and costs

Status: Accepted, 29 December 2026

## Context

A grid needs a lower and an upper price, a number of levels and an amount for each level.
The author had to choose all four alone. Record 0085 tells the author afterwards when the
steps cost more than they earn. Other platforms fill the form in for the author, some of
them with wording that reads as a forecast.

## Decision

- **`suggestGridRange`** (`GET /v1/grid-suggestion`) takes an instrument, a bar size, the money
  for the whole grid and a number of bars (30 to 500, 120 where none is given). It answers
  with the params of a GRID strategy, or with the reason there are none. It saves nothing
  and places nothing.
- **The range** is the lowest low and the highest high of the latest closed bars, restated in
  today's shares so that a split is not read as a range. Nothing is fitted and nothing is
  predicted. The look back is twice the span of the bars for coins and for daily bars, and
  twelve times for shorter bars of shares, which trade under a fifth of the time.
- **The levels** are the most, up to 50, for which two things hold. The step at the top of
  the range, where it is the smallest share of the price, is at least twice the fees and
  taxes of a buy and a sell of one level's amount, by the same cost rule as record 0085. And
  at every buying level the amount of a level, rounded down to whole lots as the order
  manager rounds it, is still an order the instrument takes: not under its smallest
  quantity and not under its smallest order value.
- **The amount of a level** is the money divided by the levels less one, rounded down, because
  the top level only sells. A suggestion never uses more than the money given.
- **No grid** is suggested with fewer than 30 closed bars, where the bars have one price,
  where no cost model takes the instrument, where even two levels leave a step under twice
  the costs, and where the money does not reach one order. Each has its own reason and a
  sentence.
- **Prices** are read with the caller's own token, so the data service applies the caller's
  own access. Without prices the request fails; there is never a suggestion from made-up
  ones. Only shares, funds and coins bought outright are taken.
- **Prices that may not be passed on** keep their line: where the instrument's provider
  forbids sharing, the answer carries `sharing_notice`, as a test of a strategy does. The
  range is two of the provider's prices, so the line must stay with it.
- **Every answer carries the same statement**: the range describes the past, it is not a
  forecast, the price can leave it, and a step above the costs does not mean a gain. The
  rules have a version, `grid-range@1`.

## Consequences

- The figure of two is a convention and was not chosen by testing. No result of any test
  was looked at to set it, so it is no attempt in the sense of record 0077.
- A suggested grid is an ordinary GRID strategy. It passes the same checks, tests and
  approvals as one typed by hand, and nothing about it is claimed to gain.
- The range of the past is the simplest reading and can be wide after one sharp move. A
  later version may offer a second reading; it would get a new rules version.
- The web form does not call the operation yet. That follows in its own change.
- Proved by `services/research/tests/test_grid_range.py` (V3-08.01, V3-01.04), with a
  property test that every suggestion meets its own rules, stays within the money and gets
  no caution about costs.
