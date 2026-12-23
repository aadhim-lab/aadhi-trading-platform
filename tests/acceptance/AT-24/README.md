# AT-24: COMP-29, Institution

**What must be proven (Version 3.0 §33.2):** Partner certified FIX/drop-copy or alternate eligible adapter, sequence recovery, basket approval and fair allocation, reconciliation and no duplicate exposure. Partner/OMS.

| | |
|---|---|
| By Day 30 | Not possible by Day 30 |
| Still needed for a pass | Certified institutional partner |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-24")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
