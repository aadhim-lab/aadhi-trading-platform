# AT-30: COMP-33, Differentiation

**What must be proven (Version 3.0 §33.2):** Prespecified fair comparison against at least two appropriate direct alternatives and existing workflow; benchmark completeness, task time/error, cost and comprehension. Product/independent reviewer.

| | |
|---|---|
| By Day 30 | Not possible by Day 30 |
| Still needed for a pass | Competitor comparison with real users |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-30")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
