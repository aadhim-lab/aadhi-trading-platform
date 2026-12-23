# AT-12: Store and support

**What must be proven (Version 3.0 §18):** Production signing, store approval/region policy, real-device crash/offline/upgrade tests, support and incident drills.

| | |
|---|---|
| By Day 30 | Not possible by Day 30 |
| Still needed for a pass | Store approval |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-12")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
