# AT-20: COMP-27, Replay

**What must be proven (Version 3.0 §33.2):** Verify historical deterministic decision or explicit unverifiable; frozen inputs, no look-ahead or order side effects, actual vs hypothetical clear. Quant and QA.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | The independent reviewer's sign-off (Quant and QA) |

What the group must prove is listed scenario by scenario in `scenarios.yaml`. Acceptance tests
go in this folder (owner: WP-19, with the work package that builds the behaviour); each names
its scenario with `@pytest.mark.scenario("AT-20.NN")` and the requirements it proves with
`@pytest.mark.req(...)`. See `tests/acceptance/README.md`.

The current status is computed from the tests by `make evidence` and is never written here.
A group is never marked PASS by a test run: PASS needs the outside evidence above and an
independent reviewer's sign-off in the tracker.
