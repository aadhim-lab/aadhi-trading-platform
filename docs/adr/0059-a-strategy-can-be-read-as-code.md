# 0059. A strategy can be read as code, and the code is never run

Status: Accepted

## Context

Version 3.0 section 8.1 asks for reviewable code next to the typed specification, and forbids
arbitrary code on the machines that trade. A strategy here is a specification of fixed parts.
A summary in words is easy to read but leaves out details, such as what
happens while a value is not known yet.

## Decision

- **The specification stays the strategy.** It is what is hashed, approved, tested and run.
- **The code is a view of it.** `strategy/as_code.py` writes it from the checked specification by
  fixed patterns, on the platform's strategy interface. Nothing a person typed freely goes into
  it, and it names the hash of the specification it was made from.
- **It is never run and never read back.** No service executes it, and there is no way to send
  code in. AT-09.07 goes on proving that.
- **Tests hold the view to what runs.** They execute the code next to the built-in strategy, for
  any strategy and any prices, and every order must be the same. AT-04.08 does so with the code
  the API returned, against a published backtest.

## Consequences

- A new kind of strategy, or a changed built-in one, needs its pattern changed with it. The tests
  fail until it is.
- The code of an old version is written by today's patterns, so its wording can change. The
  specification and its hash do not.
- The text a person writes is still read by fixed rules, not by an AI model. V3-08.02 also asks
  for that and stays open.
