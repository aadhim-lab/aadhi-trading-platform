# AT-03: Data integrity

**What must be proven (Version 3.0 §18):** Gaps, out-of-order ticks, reconnect, corporate actions, expiry; stale market blocks affected orders.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | A permitted live feed |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-03")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
