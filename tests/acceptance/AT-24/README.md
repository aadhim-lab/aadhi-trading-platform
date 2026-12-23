# AT-24: COMP-29, Institution

**What must be proven (Version 3.0 §33.2):** Partner certified FIX/drop-copy or alternate eligible adapter, sequence recovery, basket approval and fair allocation, reconciliation and no duplicate exposure. Partner/OMS.

| | |
|---|---|
| By Day 30 | Not possible by Day 30 |
| Still needed for a pass | Certified institutional partner |

What the group must prove is listed scenario by scenario in `scenarios.yaml`. Acceptance tests
go in this folder (owner: WP-19, with the work package that builds the behaviour); each names
its scenario with `@pytest.mark.scenario("AT-24.NN")` and the requirements it proves with
`@pytest.mark.req(...)`. See `tests/acceptance/README.md`.

The current status is computed from the tests by `make evidence` and is never written here.
A group is never marked PASS by a test run: PASS needs the outside evidence above and an
independent reviewer's sign-off in the tracker.
