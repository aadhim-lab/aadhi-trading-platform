# AT-05: Execution resilience

**What must be proven (Version 3.0 §18):** Duplicate requests/events, timeout UNKNOWN, late fill, cancel/replace race, partial fill; no duplicate economic order.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | Tested on a simulated venue; broker sandbox needed |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-05")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
