# AT-19: COMP-27, Passport

**What must be proven (Version 3.0 §33.2):** All admitted candidates including reject/no-trade have traceable signed evidence; verify omitted/tampered/reordered events, key rotation, stale input and storage failure. Platform/risk.

| | |
|---|---|
| By Day 30 | Internal evidence by Day 30 |
| Still needed for a pass | Independent reviewer |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-19")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
