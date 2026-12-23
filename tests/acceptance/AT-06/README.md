# AT-06: Risk invariants

**What must be proven (Version 3.0 §18):** Concurrent budget reservations never overspend; hard limits, leverage, precision, loss and kill deny forbidden exposure.

| | |
|---|---|
| By Day 30 | Internal evidence by Day 30 |
| Still needed for a pass | Independent risk reviewer |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-06")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
