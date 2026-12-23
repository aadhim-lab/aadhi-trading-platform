# AT-26: COMP-30, Assurance

**What must be proven (Version 3.0 §33.2):** Control evidence, residency, vendor controls, P0 response and DR with account/venue fencing and exact reconciliation. Security/SRE/risk.

| | |
|---|---|
| By Day 30 | Not possible by Day 30 |
| Still needed for a pass | Independent audit and staffed on-call |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-26")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
