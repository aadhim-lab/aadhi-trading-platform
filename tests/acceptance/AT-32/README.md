# AT-32: COMP-33, Release register

**What must be proven (Version 3.0 §33.2):** All critical evidence linked; tested rollback, support coverage, decision ownership, explicit disabled scope; no false claim of passed evidence. Release board.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | Release board of named people |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-32")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
