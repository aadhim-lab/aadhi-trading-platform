# 0064. A release gate lists what it still lacks

Status: Accepted, 26 December 2026

## Context

Version 3.0 sections 26 and 34.1 want a register with fixed states, vetoes that no commercial
score can average away, and board decisions with their evidence. The opening section says that
MUST items block a release, that exceptions are recorded, and that no market, partner, store
approval or trading result is assumed. ADR 0011 already keeps the tracker from claiming more
than the tests prove. Nothing said what a stage still lacks, or held what only people decide.

## Decision

- `docs/tracker/release.yaml` holds open issues, approvals, exceptions and board decisions. It
  starts empty, and an empty part means *missing*, not *fine*.
- `python -m aadhi_evidence release [GATE]` lists everything a gate lacks: BETA (simulation),
  PILOT, LIVE and EXPANSION (gates B, C and D of section 34.1). The page of every pipeline run
  shows the same in one table. There is no score.
- **Every requirement of a phase counts as MUST** for the gate of that phase: TESTED for the
  simulated beta, PASS (signed off by an independent person) from the pilot on. An exception
  needs the place where the specification calls the item preferred, a reason, a person and an
  end date, after which the item blocks again. Exceptions hold for the beta and the pilot only,
  never for a failing item and never for orders, risk or security (sections 10, 11 and 15).
- **Vetoes**: an open legal, financial, security, safety, tenant, market, evidence or staffing
  issue stops LIVE and EXPANSION whatever was voted. Open security, tenant, safety and evidence
  issues, and any issue that names a requirement of the stage, stop the beta and the pilot too.
- **A decision is for one build**: it names the hash of the source files and of the state of
  every item, which the command prints, and ends on its review date. `docs/tracker` is not in
  the hash, since the decision is written there. A later gate needs the earlier decisions to
  hold too. Of two decisions on one day the more careful one counts, and nothing counts before
  its date.
- The build may write an issue down. It cannot resolve one, approve, accept or decide: a
  program's name is refused. The file cannot tell whether a name is true; the review of its
  change must.
- **It only advises.** No service reads it, and `LIVE_TRADING_ENABLED` stays a constant.

## Consequences

The pipeline does not fail while a gate is closed, because most gates are meant to be closed
for months. Before the beta is opened to people outside, `release BETA` must be empty or each
remaining item must have its recorded exception.
