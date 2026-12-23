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
  order, and only then answers with the signed event. Only a service token with the
  `passport:append` scope may call it; the tenant comes from the token.
- **Refuses.** It will not sign a live-mode candidate, a float, an event dated in the
  future, an approval without a current risk approval, an approval over an expired candidate
  or attestation, an order event before an approval, or anything after a final decision. A
  candidate and a decision are never corrected; other events are corrected by a new
  `CORRECTION` event, and the original stays in the chain.
- **Reads.** A Passport and a timeline are built from the events. Every field without a
  value carries a typed reason (`absences`).
- **Exports.** A signed JSON manifest, with CSV and PDF copies. Exports expire after 24 hours.
- **Verifies.** `aadhi_passport.verifier` checks a manifest with public keys only and holds
  no signing code. Anyone can run it offline:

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

## Storage

`migrations/0001_passport.sql` is the PostgreSQL schema: append-only events (a trigger
refuses update and delete), row-level security on every tenant table, and an outbox row
written with each event. The service currently runs on `InMemoryPassportStore`; the
PostgreSQL store is added when the shared tenant session helper from WP-02 (ADR 0005)
is available, behind the same `PassportStore` interface. Until then the service is not fit
to hold evidence that must survive a restart.

## Failure behaviour

Has its own signing identity and no path to an order. If a required event cannot be signed and stored, the intent is not released.

## Status

Every contract operation is built and tested (`make conformance`). Open: the PostgreSQL
store and the relay that publishes the outbox to the bus.

## Run

```
make contracts
uv run uvicorn aadhi_passport.main:app --reload --port 8000
uv run pytest services/passport
```
