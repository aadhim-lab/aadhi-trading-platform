# research service

Strategy SDK and builder, backtester with walk-forward, and VORO opportunity scoring with no-trade decisions.

| | |
|---|---|
| Work package | WP-10, WP-14 |
| Lane | Decisions, Trading |
| Contract | [`packages/contracts/openapi/research.yaml`](../../packages/contracts/openapi/research.yaml) |
| Database schema | `research` (own role `svc_research`; no other service reads or writes it) |
| Tables it will own | strategies, strategy_versions, backtests, candidates, attestations, evaluations |
| Events it produces | opportunity.candidate/v1, validation.attested/v1, decision.abstained/v1, signal.intent/v1, backtest.completed/v1 |
| Events it consumes | market.quote/v1 |

## Failure behaviour

Output is a proposal only. AI output is structured and untrusted and never calculates money. If costs or confidence are unavailable, VORO abstains.

## Status

Foundation only: the service starts, answers `/healthz`, `/readyz` and `/version`, and
serves nothing else. `make conformance` lists the contract operations still to build.

## Run

```
make contracts
uv run uvicorn aadhi_research.main:app --reload --port 8000
uv run pytest services/research
```
