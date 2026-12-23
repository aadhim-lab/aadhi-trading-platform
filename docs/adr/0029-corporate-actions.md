# 0029. Corporate actions

Status: Accepted, 23 December 2026

## Context

A split, bonus issue or dividend changes what a holding is. A tradebook that spans a split
gives wrong positions unless the split is known. Exchange corporate-action lists are
published under terms that restrict reuse, and no licence is on file (see 0016). The
simulated market had no corporate actions at all.

## Decision

- **Two origins, shown on every record.**
  - `SCHEDULED`: the simulated market's own schedule, kept in the data service's seed and
    the same for everyone. It is marked `simulated: true`. It starts with one cash dividend
    a year for each simulated equity.
  - `USER_RECORDED`: entered by a person from their own statements, for an NSE or BSE
    record. It is stored for that workspace only, under forced row-level security, and is
    not checked against an exchange. It may be incomplete, and the API says where it came
    from.
- **No exchange list is copied.** When a licensed source is on file, a later record can
  add a third origin.
- **The effect on shares is an exact fraction.** `factor_numerator` over
  `factor_denominator`, in lowest terms: a 1:1 bonus is 2/1, a 10-for-4 split is 5/2, a
  dividend is 1/1. No decimal or float approximates it.
- **The data service states the action; the ledger applies it.** This service does not
  change positions, prices or candles. Recording or removing writes
  `market.corporate_action.recorded/v1` or `.removed/v1` to the outbox, numbered per
  workspace and instrument, for the ledger to consume.
- **One action of a kind per security and ex-date in a workspace.** A correction is a
  removal followed by a new record. Only the person who recorded an action can remove
  it. Nobody can add to the simulated schedule through the API.

## Consequences

- Imported NSE and BSE history can be carried across a split once someone records it. Until
  the ledger consumes the events, recording has no effect on positions.
- Simulated prices do not drop on a simulated ex-date. The generator's prices are unchanged
  by this record, so existing backtests and golden values stay valid.
- Simulated splits are left out on purpose: they would change simulated prices and
  positions, and need the ledger to apply them on the same day.
- Rights issues, mergers, demergers and symbol changes are not covered.
