# AT-30: COMP-33, Differentiation

**What must be proven (Version 3.0 §33.2):** Prespecified fair comparison against at least two appropriate direct alternatives and existing workflow; benchmark completeness, task time/error, cost and comprehension. Product/independent reviewer.

| | |
|---|---|
| By Day 30 | Not possible by Day 30 |
| Still needed for a pass | Competitor comparison with real users |

What the group must prove is listed scenario by scenario in `scenarios.yaml`. Acceptance tests
go in this folder (owner: WP-19, with the work package that builds the behaviour); each names
its scenario with `@pytest.mark.scenario("AT-30.NN")` and the requirements it proves with
`@pytest.mark.req(...)`. See `tests/acceptance/README.md`.

The current status is computed from the tests by `make evidence` and is never written here.
A group is never marked PASS by a test run: PASS needs the outside evidence above and an
independent reviewer's sign-off in the tracker.
