# 0054. What a decision was based on is frozen before it is made

Status: Accepted

## Context

V3-06.18 asks for a frozen feature snapshot with every candidate, and section 27.1 (COMP-27.3) says
that a hash is no substitute for the evidence behind it. Until now a candidate carried a name in
`feature_snapshot_id`: the version of the price history for a strategy's signal, or whatever text a
strategy sent. The signed record held the figures that came out (the forecast, the confidence) but
not the tested trades they were worked out from. Those stayed with the backtest and could be gone or
different when somebody asked why.

## Decision

- **VORO writes the copy itself, before it decides.** It holds the submission as it was evaluated
  with the served quote, the price source and the forecast, the time it was seen and the time it was
  decided, every value of the policy, the version of the cost schedule, the settings of the forecast
  rule, and the inputs that were missing. The tested trades the forecast was worked out from are a
  second content, because the signals of one strategy version share them.
- **Its name is its hash.** `feature_snapshot_id` is `features:` and the SHA-256 of the copy in
  canonical form. The candidate carries it in the first signed event of the decision, so the
  Passport vouches for the copy without holding it, and `snapshot_refs` of the Passport names it.
- **It is stored first and never changes.** The copy is stored in one transaction with the draft of the decision,
  before anything is signed. The table refuses every change and removal, also from the service that
  owns it, and refuses a content that does not have its hash. The one exception is the removal
  of a whole personal workspace (record 0045).
- **Every reading checks it.** `getOpportunitySnapshot` answers any person who may see the opportunity, and a
  service that may read the trades of a backtest, with
  four checks: the content has its hash, the signed record names that hash, the inputs are those of
  the signed candidate, and the frozen trades still give the forecast. The last one is asked only
  of the version of the forecast rule that made it: a later rule says nothing about an old copy. The signed record is asked
  from the Passport service, not from VORO's own table. If it cannot be asked there is no answer.
- **A strategy's own name for its data is kept, not trusted.** It is `source_snapshot_ref` in the
  copy. VORO has not seen that data and says nothing about it.
- **Nothing is made up afterwards.** A decision from before this record has no copy, and says so.

## Consequences

- The price history itself is not copied. The copy names its version (`dataset_hash`) and holds
  the trades the test made on it.
- Copies are not part of the export of a record. The export carries their hash. Whether one may be
  bundled depends on the rights to its prices (V3-27.06, still open).
- A copy with prices that are not for sharing carries the same line as every other figure from them.
- An order placed by hand, or a bot's own order, is not a VORO candidate. What it was based on is in
  its own signed record.
- Which rule or rate changed between two versions is seen from the policy's values in the copy. The
  cost rates are released code, and a version of them is never changed or removed.
