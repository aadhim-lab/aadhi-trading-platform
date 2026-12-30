# passport service

Trade Decision Passport: hash-chained signed events, verification and export.

| | |
|---|---|
| Work package | WP-09 |
| Lane | Decisions |
| Contract | [`packages/contracts/openapi/passport.yaml`](../../packages/contracts/openapi/passport.yaml) |
| Database schema | `passport` (own role `svc_passport`; no other service reads or writes it) |
| Tables it owns | decision_heads, passport_events, append_requests, outbox, exports, export_files, signing_keys |
| Events it produces | passport.event/v1 |
| Events it consumes | opportunity.candidate/v1, validation.attested/v1, risk.decision/v1, order.state/v1, trade.fill/v1 |

## What it does

- **Signs.** `POST /internal/v1/passport/events` checks an event against the decision's
  chain, hashes it, links it to the previous event, signs it (Ed25519) and stores it, in that
  order, and only then answers with the signed event. Only a platform
  service's own token (`service:<name>`, issued by the control service) may call it, and
  each service records only its own part (`access.py`): research the candidate, attestation,
  eligibility, proposal and a decision not to trade; risk the risk decision and the final
  decision, including an approval; the order manager order states and fills, and the candidate of an order a person
  placed by hand (strategy version `manual-order@<n>`, with no model, signal, edge or
  confidence); the ledger
  reconciliation. The tenant comes from the token.
- **Signs several at once.** `POST /internal/v1/passport/event-batches` takes up to ten events
  of one decision, each under the same checks, and stores all of them or none. The risk
  service sends its decision and the final decision together, so neither stands alone and an
  order waits for one answer.
- **Refuses.** It will not sign a live-mode candidate, a float, an event dated in the
  future, an approval without a current risk approval, an approval over an expired candidate
  or attestation, an order event before an approval, or anything after a final decision. A
  candidate and a decision are never corrected; other events are corrected by a new
  `CORRECTION` event, and the original stays in the chain.
- **Reads.** A Passport and a timeline are built from the events. Every field without a
  value carries a typed reason (`absences`).
- **Exports.** A signed JSON manifest, with CSV and PDF copies. Exports expire after 24 hours.
- **Verifies.** `aadhi_passport.verifier` checks a manifest with public keys only and holds
  no signing code. Anyone can have a file checked at `/check-record` in the web app, or with
  `POST /v1/passport/verify`, without an account
  ([ADR 0091](../../docs/adr/0091-anyone-can-have-a-record-checked.md)). Anyone can also run it
  offline:

  ```
  curl https://<host>/v1/passport/keys > keys.json
  python -m aadhi_passport.verifier manifest.json keys.json
  ```

## Signing keys

The private key is never in the repository. Production reads a key file named by
`AADHI_PASSPORT_KEY_FILE`; without it the service reports not ready and refuses to sign.
Development and tests make a throwaway key at start-up.

```
python -m aadhi_passport.keys new > keys.json              # first key
python -m aadhi_passport.keys rotate keys.json > next.json  # retire it, add a new one
```

A retired key keeps verifying events from its own period and cannot sign later ones. A
revoked key verifies nothing.

The public half of every key is also kept in the `signing_keys` table (`keyhistory.py`),
so it is backed up with the evidence. At start-up the service stores the keys of its file
and reads back any key the file no longer lists, so a Passport signed before the file was
replaced or lost still verifies. If the file contradicts the stored history (a different
public key under the same ID, or a retired or revoked key made usable again) the service
does not start.

A rotation takes effect when the service restarts with the rotated file. The old key's
period ends at that restart, not when the file was rewritten, so everything the running
service signed in between still verifies. The end is kept in the table and published at
`/v1/passport/keys`; verify with the published history, not with a copy of the key file.
From the restart on, the store refuses any event or export signed with the old key, so an
instance left running with the old file answers 503 and cannot write a Passport that would
never verify. Without a database (development only) stop the service before rotating.

To revoke a key, set its status to `REVOKED` in the key file; the table
follows at the next start. Private keys are never written to the database, so the key file
itself still needs its own safe copy: without it the service cannot sign with that key.

## Storage

With `AADHI_DATABASE_URL` set, the service keeps events, exports and its outbox in
PostgreSQL (`pgstore.PostgresPassportStore`, schema in `migrations/0001_passport.sql`):

- every statement runs in a transaction scoped to the caller's tenant with `aadhi_sdk.db`,
  so row-level security covers every read and write;
- an append locks the decision's row, then writes the event, its idempotency key and its
  bus envelope in one transaction. All three are kept, or none is;
- events are append-only: a trigger refuses update and delete, for the table owner too;
- the service refuses to start its pool as a superuser or a role that bypasses row-level
  security.

Apply the schema with the service's own role before the first start and after upgrades:

```
AADHI_DATABASE_URL=postgresql://svc_passport@host/db uv run python -m aadhi_passport.cli migrate
```

Without `AADHI_DATABASE_URL` the service keeps events in memory when `AADHI_ENV` is
`development` or `test`. In any other environment it refuses every read and write and
reports not ready, so nothing is signed that a restart would lose.

## Failure behaviour

Has its own signing identity and no path to an order. If a required event cannot be signed and stored, the intent is not released.

An export and each download of it are written to the workspace's audit trail (control service) before
the file is handed over: `passport.export.created` and `passport.export.downloaded`. If the trail cannot
take the entry, the answer is 503 and nothing is handed over. So while the control service is down, a
replay that needs an export from here cannot be made either.

## Status

Every contract operation is built and tested (`make conformance`). Open: the relay that
publishes the outbox to the bus, which needs a way to read the outbox across tenants.

## Prices that are not for sharing

Some providers let us use their prices but not show them, or anything worked out from them,
to third parties (CoinDCX is one). The market data service says which, with a `price_source`
(provider, venue, data_source, sharing) on what it serves. One rule, `aadhi_sdk.sharing`,
reads a record and words the line its copies must carry:

    Contains figures derived from CoinDCX prices. Not for sharing.

It fails closed: a source is open only if it says so or is generated or the user's own
history. A restricted source without a usable name gives "exchange prices".

Here the line is `sharing_notice` on the Passport, the timeline and the export answer; the
first cell of every row of the CSV; the top of every page of the PDF; and the file name
(`-NOT-FOR-SHARING`) and a `Sharing-Notice` header of every download. Every event is read,
superseded ones too. The JSON manifest keeps its fixed, signed form: the line is inside it
when the candidate carries it (VORO's do), where it is signed and cannot be removed.
Verification answers with a status, a count and a reason, never with anything from the
record, and no copy of a record is served without a sign-in.

## Run

```
make contracts
uv run uvicorn aadhi_passport.main:app --reload --port 8000
uv run pytest services/passport   # runs on memory and on a throwaway PostgreSQL
```

## Model changes

A governed change of a pricing model (proposed, promoted to a canary, completed, rejected
or rolled back; see the research service) has a signed, hash-chained record of its own.
The research service appends each step with `POST /internal/v1/passport/model-changes`,
and risk, compliance and the administrator read it with
`GET /v1/model-change-records/{record_id}`. A step is hashed and signed exactly as a
Passport event is, so the published keys verify it. The steps must follow in order, the
person who proposed a change cannot promote it, and no step is ever corrected. Such a
record never holds a trading event and a decision's chain never holds a step; to the
decision operations (Passport, timeline, export) the record does not exist.

## Strategy versions

The research service has each strategy version signed when it is saved, with
`POST /internal/v1/passport/strategy-versions`, and asks for the record again before every test
([ADR 0062](../../docs/adr/0062-only-signed-rules-are-tested.md)). One version has one record, for
ever: asked with other content the answer is a conflict.
