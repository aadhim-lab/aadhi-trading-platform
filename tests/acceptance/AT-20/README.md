# AT-20: COMP-27, Replay

**What must be proven (Version 3.0 §33.2):** Verify historical deterministic decision or explicit unverifiable; frozen inputs, no look-ahead or order side effects, actual vs hypothetical clear. Quant and QA.

| | |
|---|---|
| By Day 30 | Partial evidence by Day 30 |
| Still needed for a pass | Counterfactual replay, Phase 2 |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-20")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
