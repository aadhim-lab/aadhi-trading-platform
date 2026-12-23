# AT-22: COMP-28, TCA

**What must be proven (Version 3.0 §33.2):** Independently calculate golden costs across buy/sell/partial/no fill, FX and fees; lawful cohorts, missing benchmark, calibration and approval; no incorrect best-execution claim. Quant/finance.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | Real reconciled trades |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-22")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
