# Requirement tracker

The working tracker is the project's requirement tracker sheet (linked from the execution
plan). The files here are an export of it, so tests and the pipeline can check requirement
and acceptance IDs without leaving the repository.

| File | Contents |
|---|---|
| `requirements.csv` | All 447 Version 3.0 requirements across the 34 sections, with scope in the beta, completing phase, milestone, who acts, acceptance tests and spec line |
| `acceptance-tests.csv` | The 32 acceptance-test groups AT-01 to AT-32 |

Exported on 23 December 2026, when every status was SPECIFIED. WP-19 owns keeping the
export in step with the sheet.

## How evidence is linked

- A test names what it proves: `@pytest.mark.req("V3-13.01")`, `@pytest.mark.at("AT-06")`.
  `tests/guards/test_structure.py` fails if a test names an ID that is not in these files.
- A contract operation names its requirements with `x-req`.
- A requirement moves to PASS in the sheet only with a passing automated test linked to it
  and, for safety and compliance items, an independent reviewer's sign-off. Nothing in this
  repository can mark a requirement or an acceptance group as passed.
