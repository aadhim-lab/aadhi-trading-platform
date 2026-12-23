# 0011. Acceptance evidence: what a test run may claim

Status: Accepted, 23 December 2026

## Context

The owner's rule is that static screens, mock responses and placeholders are not done, and
that the tracker shows only what is verified. Version 3.0 section 33.2 asks that each test
records requirement, build, environment, expected and actual result, reviewer and evidence
hash, and AT-32 forbids any false claim of passed evidence. Seven threads add tests at once,
so the link between a test and the tracker must be checked by a machine, not by review.

## Decision

- **Scenarios.** Each of the 32 acceptance groups has `tests/acceptance/AT-NN/scenarios.yaml`:
  the separate things the group must prove, clause by clause from sections 18 and 33.2. A
  scenario is `automated` (a test here can prove it) or `external` (it needs people, partners
  or real-world data; no test may stand in for it). Scenario IDs are never reused.
- **Links.** `req` and `at` markers may be used on any test. A test under
  `tests/acceptance/AT-NN/` is an acceptance test: it must name a scenario of that group and
  a requirement, and may not be skipped or expected to fail. Web and mobile tests link by
  putting the IDs in the test name. Every link is checked when tests are collected; a broken
  one stops the run.
- **Levels.** Computed from the results of one build, never typed by hand:

  | Level | Meaning |
  |---|---|
  | SPECIFIED | Nothing that passes is linked |
  | IN TEST | Passing tests name it, but it is not closed yet |
  | TESTED | Closed: every scenario listed as closing it is proven by a passing acceptance test that names it, and no linked test fails |
  | FAILING | A linked test fails |
  | PASS | TESTED and signed off by a named independent reviewer in `docs/tracker/signoffs.csv` |

  Naming a requirement on a test is evidence for it, not proof of all of it. A requirement
  is closed only through the `closes` lists in the scenario files: they say which scenarios
  together cover it, and all of them must be proven. A group is TESTED when every automated
  scenario is proven. Only a real pass counts: a
  skipped test, an expected failure and an unexpected pass of an expected failure are not
  evidence.
- **No false claims.** The pipeline fails when `docs/tracker` shows a level above what the
  build proves, when PASS lacks a complete sign-off by a named person, or when a linked test
  failed or did not run. `make tracker-sync` sets the export from the evidence and can lower
  a status as well as raise it.
- **Records.** Each test result is one hashed record; the bundle of a build
  (`evidence.json`) has one hash over everything and is kept as a pipeline artifact. The
  tool lives in `tools/evidence` as a workspace package so that pytest loads it everywhere.

## Consequences

- TESTED is internal evidence that something works in simulation. Whether it is enough is
  what the independent review judges; the tool cannot grant PASS.
- Removing or breaking a test that supports a claimed status fails the build until the
  tracker is synced down. That is intended.
- Closing a requirement is a deliberate, reviewable line in a scenario file. The reviewer
  of that change checks that the listed scenarios really cover the whole requirement.
- The tracker sheet is updated from the generated `requirements.csv` and
  `acceptance-tests.csv`, not edited by hand.
