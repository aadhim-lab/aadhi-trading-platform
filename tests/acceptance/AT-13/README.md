# AT-13: Opportunity and abstention

**What must be proven (Version 3.0 §18):** Cost, liquidity, stale-data and confidence scenarios; no order for ineligible/no-trade candidates; every decision has evidence.

| | |
|---|---|
| By Day 30 | Internal evidence by Day 30 |
| Still needed for a pass | Independent reviewer |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-13")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
