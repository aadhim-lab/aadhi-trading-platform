# AT-31: COMP-33, Cross-platform assurance

**What must be proven (Version 3.0 §33.2):** Import, candidate, Passport export/verify, replay, TCA, paper, risk/revoke and supported live controls across web, Android, iPhone, API; rights and app approvals. Client QA/security.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | Store builds and enterprise API |

What the group must prove is listed scenario by scenario in `scenarios.yaml`. Acceptance tests
go in this folder (owner: WP-19, with the work package that builds the behaviour); each names
its scenario with `@pytest.mark.scenario("AT-31.NN")` and the requirements it proves with
`@pytest.mark.req(...)`. See `tests/acceptance/README.md`.

The current status is computed from the tests by `make evidence` and is never written here.
A group is never marked PASS by a test run: PASS needs the outside evidence above and an
independent reviewer's sign-off in the tracker.
