# Requirement tracker

The working tracker is the project's requirement tracker sheet (linked from the execution
plan). The files here are an export of it, so tests and the pipeline can check requirement
and acceptance IDs without leaving the repository.

| File | Contents |
|---|---|
| `requirements.csv` | All 447 Version 3.0 requirements across the 34 sections, with scope in the beta, completing phase, milestone, who acts, acceptance tests and spec line |
| `acceptance-tests.csv` | The 32 acceptance-test groups AT-01 to AT-32 |
| `release.yaml` | Open issues, approvals, exceptions and board decisions: what only people decide about a release (ADR 0064) |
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

## Moved out of the 30-day beta

Moved, not dropped: each stays in the tracker, unbuilt and untested, until it is done.

| ID | Moved on | Why | Must be done before |
|---|---|---|---|
| V3-06.22, the register of partner contracts and compliance approvals, with scenario AT-17.07 (a lapsed entitlement stops new exposure) | 24 December 2026 | The beta trades simulated money only and has no partner, so there is no contract, approval or entitlement to record. Decided by the project's coordinator, to whom the owner left it | The first real partner or the first real money, whichever comes first |

## Limits by design

What a reader could take for granted from a requirement, and does not hold today.

| ID | Limit |
|---|---|
| V3-08.07, approved strategy versions | Rolling back to an earlier approved version does not stop bots that run the version rolled back from: it stays approved, and each bot is stopped by itself |
| V3-08.07, approved strategy versions | An approval cannot be withdrawn. Suspending the strategy does that job: its bots halt |

## How evidence is linked

- A test names what it proves: `@pytest.mark.req("V3-13.01")`, `@pytest.mark.at("AT-06")`,
  and for acceptance tests `@pytest.mark.scenario("AT-06.01")`. The run stops if a test
  names an ID that is not in these files or in the group's `scenarios.yaml`.
- A contract operation names its requirements with `x-req`.
- The pipeline's acceptance job fails if these files show a status above what the build's
  tests prove, or a PASS without a complete sign-off. Nothing in this repository can mark a
  requirement or an acceptance group as passed on its own. Rules: `docs/adr/0011-acceptance-evidence.md`.
