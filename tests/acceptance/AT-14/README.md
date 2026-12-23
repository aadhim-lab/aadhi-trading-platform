# AT-14: Independent strategy promotion

**What must be proven (Version 3.0 §18):** Locked holdout, benchmark, uncertainty, net costs, reviewer separation, champion/challenger and rollback; reject inadequate evidence.

| | |
|---|---|
| By Day 30 | Not possible by Day 30 |
| Still needed for a pass | 30 days on a permitted feed and an independent reviewer |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-14")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
