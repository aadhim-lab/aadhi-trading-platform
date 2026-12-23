# replay service

Replay of stored decisions against their original inputs.

| | |
|---|---|
| Work package | WP-11 |
| Lane | Decisions |
| Contract | [`packages/contracts/openapi/replay.yaml`](../../packages/contracts/openapi/replay.yaml) |
| Database schema | `replay` (own role `svc_replay`; no other service reads or writes it) |
| Tables it will own | replays |
| Events it produces | replay.completed/v1 |
| Events it consumes | passport.event/v1 |

## Failure behaviour

Runs with no order access and no venue credentials. What cannot be reconstructed is reported as UNVERIFIABLE.

## What it does

`POST /v1/replays` with `replay_type: EVIDENCE` fetches the decision's signed manifest from
the Passport service, has it verified, and re-runs VORO's decision from the inputs recorded
in the candidate event, as of the moment the decision was first made and with the policy
and fee schedule versions the record names. The result is:

- `MATCHED`: the same numbers, the same validator result and the same decision.
- `MISMATCHED`: they differ; `differences` names what did not reproduce.
- `UNVERIFIABLE`: the record lacks inputs, names rules that are not known, or its
  signatures do not hold. It is never a guess.

Replay reads only the Passport service. It has no client for orders, risk, venues or market
data, and it adds no event to the decision it replays. It imports VORO's rules
(`aadhi_research.voro`) as a library, because replaying the original rules means running them.

## Status

Evidence replay is built and tested (`tests/acceptance/AT-20`, scenarios 01 to 05).
Counterfactual replay is Phase 2 and is refused. It verifies VORO's own decision; a later
decision by risk or a person is not re-run. 

Replay reads the Passport service at `AADHI_PASSPORT_URL` with its own token from the control
service (`AADHI_CONTROL_URL`, `AADHI_SERVICE_SECRET`); if any of the three is missing it
answers "temporarily unavailable". `tests/test_real_run.py` runs control, Passport, VORO and
replay together with real tokens and PostgreSQL. 

With `AADHI_DATABASE_URL` set, jobs and their events are kept in PostgreSQL (`pgstore.py`,
`migrations/0001_replay.sql`), every statement scoped to the caller's tenant. Apply the
schema with `uv run python -m aadhi_replay.cli migrate`. Without a database, memory is used
in development and tests only; elsewhere replay refuses requests and reports not ready.

## Run

```
make contracts
uv run uvicorn aadhi_replay.main:app --reload --port 8000
uv run pytest services/replay
```
