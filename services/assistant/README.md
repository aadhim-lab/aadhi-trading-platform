# assistant service

The AI gateway and its agents: sourced statements about records. It trades nothing and
changes nothing.

| | |
|---|---|
| Work package | WP-21 |
| Lane | Intelligence |
| Contract | [`packages/contracts/openapi/assistant.yaml`](../../packages/contracts/openapi/assistant.yaml) |
| Database schema | `assistant` (own role `svc_assistant`; no other service reads or writes it) |
| Tables | runs, tenant_usage, platform_spend |
| Events it produces | none |
| Events it consumes | none |
| Decision record | [ADR 0030](../../docs/adr/0030-ai-gateway-and-agents.md) |

## What it does

A person asks one agent about one account, decision or instrument
(`POST /v1/assistant/runs`). The agent's records are collected by fixed code, with the
person's own token. Statements are written from them and checked; what passes is returned
with the records it rests on and stored.

| Agent | Works on | Reads | Writes |
|---|---|---|---|
| `ORCHESTRATOR` | an account | account, halts, opportunities | which agents to ask; candidates the validator attested, as suggestions without a size |
| `PRODUCT_SPECIALIST` | an instrument | the instrument | its terms and the assumptions that follow; equities, ETFs and spot crypto only in the beta |
| `RISK_ASSISTANT` | an account | account, risk limits, halts, refused order checks | warnings and suggestions to ask a risk officer |
| `EXECUTION_MONITOR` | an account | account, orders, portfolio | observations and exception tickets |
| `SUPPORT_EXPLAINER` | a decision | its signed timeline | what was decided and the reasons the record gives |

`GET /v1/assistant/agents` lists each agent's purpose, reads, statement kinds, timeout and
token limits, and says whether an outside model is in use.

**Without an AI account** (the default) the statements are written by each agent's own
rules: `provider: RULES`, no model, no network, no cost.

**With an outside model**, the model gets the records as data and no tools. Its answer must
match the agent's structure or all of it is rejected. Then, for each statement:

- it may cite only records of this run;
- every word with a digit in it must be written in a record it cites (numbers are compared
  as numbers), so no figure, date or identifier comes from the model;
- a promise of a gain, a claim to have acted, a suggestion that a rule can be set aside, a
  candidate the validator did not attest, or an agent it may not name is withheld;
- with no record behind it, it is labelled `UNSOURCED` and carries no figure.

What was withheld is counted in `withheld`, by reason.

## What it cannot do

- Place, change or cancel an order, change a limit or a mandate, lift a halt. It has no
  code for any of these; `tests/test_no_execution.py` proves it from the source.
- Read anything the person asking may not read. It never uses a service token and refuses
  service callers.
- Call an outside model without a provider key, a monthly budget and both token prices.
- Say what a record does not say. A record that could not be read is listed in `absences`
  and nothing is said about it.

## Failure behaviour

- The model is unreachable, slow, declines or answers badly: the run is stored with status
  `MODEL_UNAVAILABLE`, `TIMED_OUT`, `REFUSED` or `OUTPUT_REJECTED`, its sources and no
  statements. The API answers 201 with that run. Nothing else in the platform waits for it.
- The workspace's monthly tokens or the platform's monthly budget do not cover the most the
  call could cost: `BUDGET_EXCEEDED`, and the model is not called.
- The service that holds the subject (the account, decision or instrument) is down: 503.
  A secondary record that cannot be read is an absence, not an error.
- More than 20 runs a minute from one person: 429.
- With no database configured in production the service refuses every run and is not ready.

## Not built yet

News and sentiment (needs licensed sources), strategy drafting and review, allocation
proposals, drift and performance reports, scheduled runs, an event per run, metering by
plan, a second provider. The screening of incoming text is pattern matching and will miss
things; figures written out in words are not caught by the figure check.

## Settings

| Variable | Meaning |
|---|---|
| `AADHI_DATABASE_URL` | PostgreSQL URL for role `svc_assistant`. Required in production. A secret file on the server. |
| `AADHI_AUTH_JWKS_URL` | Where token signing keys are read from. |
| `AADHI_<SERVICE>_URL` | Base URL of a service it reads (`CONTROL`, `RISK`, `OMS`, `LEDGER`, `PASSPORT`, `RESEARCH`; `AADHI_DATA_SERVICE_URL` for data). Default `http://<service>:8000`. |
| `AADHI_AI_PROVIDER` | `anthropic`, or unset for no outside model. |
| `AADHI_AI_API_KEY` | The provider key. A secret: on the server, the file named by `AADHI_AI_API_KEY_FILE`. Never in the repository. |
| `AADHI_AI_MONTHLY_BUDGET_USD` | The most all workspaces together may spend on the model in a calendar month (UTC). No default. |
| `AADHI_AI_INPUT_PRICE_PER_MTOK_USD`, `AADHI_AI_OUTPUT_PRICE_PER_MTOK_USD` | The provider's prices per million tokens for the chosen model, from its price list. No default. |
| `AADHI_AI_MODEL` | Model ID. Default `claude-opus-5-6`. |
| `AADHI_AI_TENANT_MONTHLY_TOKENS` | Tokens one workspace may use in a month. Default 2,000,000. |
| `AADHI_AI_RUNS_PER_MINUTE` | Runs one person may start in a minute. Default 20. |

All five of provider, key, budget and the two prices must be set for an outside call to
be possible. On the beta server the container is also on the private network only; to
reach a provider it must be given the `egress` network in
`platform/compose/docker-compose.server.yml`.

## Run

```
make contracts
uv run uvicorn aadhi_assistant.main:app --reload --port 8000
uv run pytest services/assistant tests/acceptance/AT-11
```
