# AT-31: COMP-33, Cross-platform assurance

**What must be proven (Version 3.0 §33.2):** Import, candidate, Passport export/verify, replay, TCA, paper, risk/revoke and supported live controls across web, Android, iPhone, API; rights and app approvals. Client QA/security.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | Store builds and enterprise API |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-31")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
