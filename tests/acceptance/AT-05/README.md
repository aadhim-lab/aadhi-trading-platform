# AT-05: Execution resilience

**What must be proven (Version 3.0 §18):** Duplicate requests/events, timeout UNKNOWN, late fill, cancel/replace race, partial fill; no duplicate economic order.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | Tested on a simulated venue; broker sandbox needed |

What the group must prove is listed scenario by scenario in `scenarios.yaml`. Acceptance tests
go in this folder (owner: WP-19, with the work package that builds the behaviour); each names
its scenario with `@pytest.mark.scenario("AT-05.NN")` and the requirements it proves with
`@pytest.mark.req(...)`. See `tests/acceptance/README.md`.

The current status is computed from the tests by `make evidence` and is never written here.
A group is never marked PASS by a test run: PASS needs the outside evidence above and an
independent reviewer's sign-off in the tracker.
