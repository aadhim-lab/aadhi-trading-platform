# AT-18: Competitive evidence

**What must be proven (Version 3.0 §18):** Comparable real product/workflow benchmark, independent review and supported marketing claims; record gaps and tradeoffs.

| | |
|---|---|
| By Day 30 | Not possible by Day 30 |
| Still needed for a pass | Access to competitor products |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-18")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
