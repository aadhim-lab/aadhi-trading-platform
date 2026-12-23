# AT-19: COMP-27, Passport

**What must be proven (Version 3.0 §33.2):** All admitted candidates including reject/no-trade have traceable signed evidence; verify omitted/tampered/reordered events, key rotation, stale input and storage failure. Platform/risk.

| | |
|---|---|
| By Day 30 | Internal evidence by Day 30 |
| Still needed for a pass | Independent reviewer |

What the group must prove is listed scenario by scenario in `scenarios.yaml`. Acceptance tests
go in this folder (owner: WP-19, with the work package that builds the behaviour); each names
its scenario with `@pytest.mark.scenario("AT-19.NN")` and the requirements it proves with
`@pytest.mark.req(...)`. See `tests/acceptance/README.md`.

The current status is computed from the tests by `make evidence` and is never written here.
A group is never marked PASS by a test run: PASS needs the outside evidence above and an
independent reviewer's sign-off in the tracker.
