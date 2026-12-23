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

## Status

Foundation only: the service starts, answers `/healthz`, `/readyz` and `/version`, and
serves nothing else. `make conformance` lists the contract operations still to build.

## Run

```
make contracts
uv run uvicorn aadhi_replay.main:app --reload --port 8000
uv run pytest services/replay
```
