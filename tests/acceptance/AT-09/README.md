# AT-09: Security

**What must be proven (Version 3.0 §18):** OWASP web/mobile/API tests, auth abuse, secret leakage, dependency scan, sandbox escape, tenant isolation, pentest closure.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | Independent penetration test |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-09")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
