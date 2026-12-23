# Requirement tracker

The working tracker is the project's requirement tracker sheet (linked from the execution
plan). The files here are an export of it, so tests and the pipeline can check requirement
and acceptance IDs without leaving the repository.

| File | Contents |
|---|---|
| `requirements.csv` | All 447 Version 3.0 requirements across the 34 sections, with scope in the beta, completing phase, milestone, who acts, acceptance tests and spec line |
| `acceptance-tests.csv` | The 32 acceptance-test groups AT-01 to AT-32 |

| `signoffs.csv` | Independent reviewers' sign-offs (`ID,Reviewer,Role,Date,Evidence bundle hash,Reference`). Absent until the first review |

The Status and Evidence columns are set from the test results by `make tracker-sync`
(WP-19), never by hand, and the sheet is updated from the same output.

## Status levels

| Status | Meaning |
|---|---|
| SPECIFIED | Nothing that passes is linked to it |
| IN TEST | Passing tests name it, but it is not closed yet |
| TESTED | Closed: every acceptance scenario listed as closing it (`closes` in `scenarios.yaml`) is proven by a passing test that names it, and no linked test fails. Internal evidence, in simulation |
| FAILING | A linked test fails |
| PASS | TESTED, and signed off by a named independent reviewer in `signoffs.csv` |

## How evidence is linked

- A test names what it proves: `@pytest.mark.req("V3-13.01")`, `@pytest.mark.at("AT-06")`,
  and for acceptance tests `@pytest.mark.scenario("AT-06.01")`. The run stops if a test
  names an ID that is not in these files or in the group's `scenarios.yaml`.
- A contract operation names its requirements with `x-req`.
- The pipeline's acceptance job fails if these files show a status above what the build's
  tests prove, or a PASS without a complete sign-off. Nothing in this repository can mark a
  requirement or an acceptance group as passed on its own. Rules: `docs/adr/0011-acceptance-evidence.md`.
