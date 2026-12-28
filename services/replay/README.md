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

## What if

`replay_type: COUNTERFACTUAL` with an `alternative` works out what another choice would have
decided and expected (`counterfactual.py`, record 0066). The alternative is doing nothing,
another `quantity` or `side`, a lower `confidence`, or an `expected_move_share` between 0 and
1. Nothing that became known later can be put in: there is no field for a price, a cost, a
rule or a better forecast. The record is checked first, and without a match the answer is
`UNVERIFIABLE`. `counterfactual` in the answer holds the versions used, the estimated cost,
how much of the size shown it needed, the range of the forecast after costs and `limits`,
the list of what the estimate leaves out. A screen shows `label` and `limits` with it.

## Expected, actual and hypothetical

Every replay answer carries `results` with three separate things (Version 3.0 section 27.3):

- `expected`: what the signed record says the decision forecast when it was made.
- `actual`: what the signed record says happened afterwards: orders, their last state, fills
  and whether the books were reconciled. It has no field for an amount of money. Amounts are
  in the reconciled books that `outcome_ref` names.
- `hypothetical`: what the re-run worked out. It did not happen and nothing was traded on it.

Each has its `kind`, a fixed `label` to show beside it, and `simulated`. A result that cannot
be relied on or could not be worked out is absent with a reason, never guessed. The same three
are in `replay.completed/v1` and in the report, `GET /v1/replays/{replay_id}/report`, a CSV
with one row per result where every row carries its kind and label. A screen or document that
shows a replay figure shows its `label` with it.

## Status

Evidence replay is built and tested (`tests/acceptance/AT-20`, scenarios 01 to 06).
Counterfactual replay is built and tested (scenario 07). Evidence replay verifies VORO's own decision; a later
decision by risk or a person is not re-run. 

Replay reads the Passport service at `AADHI_PASSPORT_URL` with its own token from the control
service (`AADHI_CONTROL_URL`, `AADHI_SERVICE_SECRET`); if any of the three is missing it
answers "temporarily unavailable". `tests/test_real_run.py` runs control, Passport, VORO and
replay together with real tokens and PostgreSQL. 

With `AADHI_DATABASE_URL` set, jobs and their events are kept in PostgreSQL (`pgstore.py`,
`migrations/0001_replay.sql`), every statement scoped to the caller's tenant. Apply the
schema with `uv run python -m aadhi_replay.cli migrate`. Without a database, memory is used
in development and tests only; elsewhere replay refuses requests and reports not ready.

## Prices that are not for sharing

Some providers let us use their prices but not show them, or anything worked out from them,
to third parties (CoinDCX is one). The market data service says which, with a `price_source`
(provider, venue, data_source, sharing) on what it serves. One rule, `aadhi_sdk.sharing`,
reads a record and words the line its copies must carry:

    Contains figures derived from CoinDCX prices. Not for sharing.

It fails closed: a source is open only if it says so or is generated or the user's own
history. A restricted source without a usable name gives "exchange prices".

A replay of such a record carries the same `sharing_notice`, and its report has the line as
the first cell of every row and `-NOT-FOR-SHARING` in its file name.

## Run

```
make contracts
uv run uvicorn aadhi_replay.main:app --reload --port 8000
uv run pytest services/replay
```
