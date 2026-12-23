# AT-08: Legal enforcement

**What must be proven (Version 3.0 §18):** Every country/product/account/strategy combination verified; disabled mode cannot be bypassed by API/client.

| | |
|---|---|
| By Day 30 | Not possible by Day 30 |
| Still needed for a pass | Counsel and broker approvals |
| Status | SPECIFIED: no acceptance evidence yet |

Acceptance tests for this group go in this folder (owner: WP-19, with the work package that
builds the behaviour). Mark each test with `@pytest.mark.at("AT-08")` and the requirement IDs
it proves with `@pytest.mark.req(...)`. A group is never marked PASS here: PASS needs the
recorded evidence and an independent reviewer's sign-off in the tracker.
