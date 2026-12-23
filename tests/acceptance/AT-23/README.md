# AT-23: COMP-29, Terminal and lifecycle

**What must be proven (Version 3.0 §33.2):** Chart/replay/depth availability, chain/Greeks/payoff, corporate actions and expiry/assignment, native devices, accessibility, correct risk/mode. Product/QA/risk.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | Options and lifecycle, Phase 5 |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-23")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
