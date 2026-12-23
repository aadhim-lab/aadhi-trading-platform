# AT-15: Partner and policy expiry

**What must be proven (Version 3.0 §18):** Expired/suspended connector or legal scope blocks new exposure across clients/API; cancellation and reconciliation still available.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | A real partner contract |

What the group must prove is listed scenario by scenario in `scenarios.yaml`. Acceptance tests
go in this folder (owner: WP-19, with the work package that builds the behaviour); each names
its scenario with `@pytest.mark.scenario("AT-15.NN")` and the requirements it proves with
`@pytest.mark.req(...)`. See `tests/acceptance/README.md`.

The current status is computed from the tests by `make evidence` and is never written here.
A group is never marked PASS by a test run: PASS needs the outside evidence above and an
independent reviewer's sign-off in the tracker.
