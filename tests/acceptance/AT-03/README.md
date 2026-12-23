# AT-03: Data integrity

**What must be proven (Version 3.0 §18):** Gaps, out-of-order ticks, reconnect, corporate actions, expiry; stale market blocks affected orders.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | A permitted live feed |

What the group must prove is listed scenario by scenario in `scenarios.yaml`. Acceptance tests
go in this folder (owner: WP-19, with the work package that builds the behaviour); each names
its scenario with `@pytest.mark.scenario("AT-03.NN")` and the requirements it proves with
`@pytest.mark.req(...)`. See `tests/acceptance/README.md`.

The current status is computed from the tests by `make evidence` and is never written here.
A group is never marked PASS by a test run: PASS needs the outside evidence above and an
independent reviewer's sign-off in the tracker.
