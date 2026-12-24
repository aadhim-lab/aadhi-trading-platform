# 0009. Pipeline: what runs on every pull request

Status: Accepted, 23 December 2026

## Context

Version 3.0 section 16.2 describes the full pipeline through signed images and staged
rollout. There is no server yet, so nothing is deployed in this step.

## Decision

Every pull request and every push to `main` runs, in GitHub Actions:

1. **contracts**: bundle and rule check, OpenAPI lint, generation of all three clients, and
   a breaking-change comparison with the base branch.
2. **python**: lint, format check, type check, and all tests including the repository guards.
3. **typescript**: type check and tests.
4. **dart**: money tests and analysis of the generated mobile client.
5. **security**: secret scan of the full history. The scan of the packages for known
   vulnerabilities is an acceptance test (AT-09.06) and blocks the merge.

Actions are pinned to major versions for now. Images are built by commit, never `latest`.

Added later by their owners: image build with SBOM and signing, deployment and rollback
(WP-03), the acceptance-test harness (WP-19), mobile builds on macOS runners (WP-18), and
security and load tests (WP-20).

## Consequences

- A green build means the contract is coherent, the three money implementations agree, and
  no guard is broken. It does not mean a requirement is accepted.
- No test may be skipped or disabled to get a green build.
