# AT-15: Partner and policy expiry

**What must be proven (Version 3.0 §18):** Expired/suspended connector or legal scope blocks new exposure across clients/API; cancellation and reconciliation still available.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | A real partner contract |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-15")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
