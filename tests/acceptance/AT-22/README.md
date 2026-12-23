# AT-22: COMP-28, TCA

**What must be proven (Version 3.0 §33.2):** Independently calculate golden costs across buy/sell/partial/no fill, FX and fees; lawful cohorts, missing benchmark, calibration and approval; no incorrect best-execution claim. Quant/finance.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | Real reconciled trades |

What the group must prove is listed scenario by scenario in `scenarios.yaml`. Acceptance tests
go in this folder (owner: WP-19, with the work package that builds the behaviour); each names
its scenario with `@pytest.mark.scenario("AT-22.NN")` and the requirements it proves with
`@pytest.mark.req(...)`. See `tests/acceptance/README.md`.

The current status is computed from the tests by `make evidence` and is never written here.
A group is never marked PASS by a test run: PASS needs the outside evidence above and an
independent reviewer's sign-off in the tracker.
