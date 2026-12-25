# 0018. Risk engine: pure rules, reservations under one lock, halts that persist

Status: Accepted, 23 December 2026

## Context

Version 3.0 section 11 requires a deterministic risk engine that runs apart from AI, fails
closed, never lets concurrent orders overspend a budget, and has a kill switch that is
signed, idempotent and lifted only by a person. Execution plan rule 2: every order intent
passes the risk service, and if risk cannot answer, the answer is no.

## Decision

- **The rules are a pure function** (`aadhi_risk.engine.evaluate`). It reads no clock,
  database, network or model. Everything it may use is an argument, and it returns every
  check it made. A fact it needs and does not have is a failed check, never an assumption.
- **One lock per account.** Every decision for an account runs in one PostgreSQL
  transaction that first locks the account's row. The check and the reservation are one
  step, so two orders cannot both be approved against the same remaining budget.
- **Exposure is worst case.** Per instrument it is
  `max(|position + pending buys|, |position - pending sells|)`. An order that does not raise
  that figure adds no exposure, so exposure, loss and drawdown limits never trap an account
  in a position it is reducing. A halt is different: it refuses every new order.
- **Risk keeps its own exposure book.** Positions are built from the fills the order manager
  reports when it releases a reservation, in the same transaction that reduces the
  reservation. The ledger stays the book of record; risk asks it only for the account's
  equity. Prices and instrument terms come from the data service. Both are asked through
  their APIs with the risk service's own token. If either cannot answer, the decision is a
  recorded rejection.
- **Reservation states.** `HELD` is a short approval (30 seconds). The order manager
  confirms it just before sending; the confirmation rechecks the intent hash, the expiry,
  halts, the mandate and the connector and legal rule, and marks it confirmed (stored as `WORKING`, sent as `HELD` with `confirmed: true`). An ambiguous submission makes it `LOCKED_UNKNOWN`: its
  exposure stays held, the account takes on no new exposure, and only reconciliation
  evidence or a fill settles it. A fill is applied once per venue execution ID and always
  moves the position, even after a cancel.
- **Limits belong to people.** Only a person with the administrator or risk officer role
  changes a policy, approves a mandate or lifts a halt. No service token can, so no AI,
  strategy or plan can raise a limit. Platform ceilings apply on top of every policy, and a
  limit a policy leaves out takes the platform default.
- **Halts** are rows in the database, signed with the risk service's Ed25519 key, one active
  halt per scope, each with the next kill epoch. Anyone who can act in a scope can halt it,
  services included. Lifting one needs a person with authority, a note, confirmed
  reconciliation and no unknown orders in scope. A halt does not close positions; forced
  liquidation is a separate procedure.
- **The risk day** for the daily loss limit starts at midnight Asia/Kolkata. The opening
  mark is the last equity risk saw before the day began; the peak is the highest it has seen.
- **Market conduct** (V3-11.08) is checked on every intent, from the account's own
  reservations in the instrument. `self_trade` refuses an order that reaches the limit of an
  open order of the same account on the other side; a market order reaches the far side of
  the quote, and anything when there is no quote. A stop without a limit is in no book until
  it is triggered, so it neither reaches nor is reached. Three counts bound layering and
  churn: orders open at once, orders approved in 24 hours and orders ended without a fill in
  an hour, each per instrument. The three numbers are the platform's (`limits.py`), the
  same for every account, and no policy can loosen them.
  The owner is the account: two accounts of one workspace may belong to different clients.
- **Liquidity** (V3-11.06) is checked for an order that adds exposure, never for one that
  only reduces a position. The spread may be at most 2% of the mid price. An order that
  trades at once (a market order, or a limit at or through the far side of the quote) may be
  at most the size displayed on the side it takes, and any order at most 10% of the volume
  traded. These are the platform's numbers too. A feed that carries no size or volume is
  recorded on the decision as "not provided" and the order goes on, unless the platform sets
  `require_liquidity_data`, which turns the gap into a refusal. It is off for the beta
  because not every simulated feed carries the figures. Stale quotes and the price collar
  were already checked; an estimate of market impact belongs to the cost model in research.
- **The audit trail** (V3-15.02, V3-06.15). Every change a person makes in risk (limits,
  a mandate proposed, approved or revoked, a halt and its resume) is written to
  `audit_outbox` in the transaction of the change, with the verified caller as the actor and
  the values before and after. A deliverer hands the rows to the control service's
  `recordAuditEvent` afterwards, in order within a tenant, with the row's number as the
  idempotency key, and tries again with a growing wait (2 seconds up to 5 minutes) for as
  long as it takes. No request waits for the audit store, so an outage delays a record and
  never a halt. A refused record is kept and tried again too: it is a fault to repair.
- **The status a person reads** (`getRiskStatus`) is worked out by the functions a decision
  uses: `account_marks` for the opening mark and the peak, `engine.day_loss` and
  `engine.drawdown_pct` for the arithmetic. It reads REACHED exactly when the engine refuses
  new exposure for a loss limit, NEAR_LIMIT from 80% of either limit, and UNKNOWN with a
  reason when the ledger gives no value or the currency is not the policy's. Reading it
  writes nothing: the marks still move only when a decision is made.
- **Trades placed elsewhere** (V3-01.12). Risk takes `import.trade/v1` from the import
  service at `applyRiskEvents` and moves each trade into the position its limits are checked
  on, with the same function that books a fill. A trade is applied once, by event ID and by
  trade ID; a correction (`supersedes`) takes the earlier trade out again by booking its
  opposite, whether it arrives before or after the trade it corrects. A trade whose
  instrument the data service does not know cannot be valued: it is kept as PARKED, and the
  check `external_trades_counted` refuses new exposure in that account until it is counted.
  Parked trades are tried again on every delivery and once a minute. When the data service
  cannot be reached at all the delivery answers 503 and the relay sends it again.
- **Loss limits watched after the trade** (V3-06.10). A decision refuses new exposure at a
  loss limit, but only when somebody sends an order. `monitor.check` looks without one, for
  every account that holds a position or has an order in flight, with the figures a decision
  uses. The order manager asks on every pass of its worker (`checkLossLimits`) and risk asks
  itself every 30 seconds, so a limit reached through prices alone is noticed as well as one
  reached through a fill. A limit newly reached is stored as a breach and published once as
  `risk.limit/v1`; when it ends (a new day, a recovery or a changed limit) it is cleared and
  published once more, and a later breach has a new ID. The answer names the orders in
  flight that would leave their position larger, and the order manager cancels those. An
  order that only reduces a position is never named, and nothing is halted: a halt refuses
  every new order, including the way out, and stays a person's decision. When the ledger
  cannot give the account's value nothing is opened and nothing is cleared.
- **A price two sources disagree about** (V3-11.09). The data service marks such a quote
  `disputed` and stale. The check `feeds_agree` refuses the order with STALE_DATA and names
  the cause, and a disputed price is never used to value an order. The stale flag stays the
  floor: the order is refused even where the new field is not read.
- **Books that do not reconcile** (V3-12.02). The ledger announces a difference it cannot
  explain as `reconcile.exception/v1`. Risk keeps the open cases, and `books_reconciled`
  refuses every order that would add exposure in that account. Orders that only reduce a
  position pass and the emergency stop is untouched. The loss limit watch names the
  account's resting orders that would add exposure, so the order manager cancels them.
  Only the ledger resolving the case (`reconcile.resolved/v1`) lifts the block; both
  topics are routed to risk together, never one without the other. This is not a halt: a halt refuses
  every order, and a person lifts it.
- **Splits and bonus issues** (V3-01.12). Risk takes the data service's
  `market.corporate_action.recorded/v1` and `removed/v1` and, from the start of the ex-date
  (UTC), counts the position in the new shares by the ledger's rules: whole shares, the
  fraction dropped at the action, the position's cost unchanged, a removed action no longer
  applied. For an instrument with such an action the position is worked out again from its
  trades and fills in the order they happened, because a running total cannot give the
  ledger's answer once a trade arrives late or an action is removed. A property test books
  the same trades and actions in the ledger's own code and compares the share counts.
  Limit: a fill is placed by the time risk applied it, the ledger by its execution time;
  these could fall on different sides of an ex-date only for a fill within moments of
  midnight UTC in an instrument that has a recorded action.

## Consequences

- Until the ledger serves `getPortfolio`, a deployed risk service rejects every intent with
  the check `account_state`. That is the intended fail-closed behaviour, not a fault.
- Instruments priced in a currency other than the account's are rejected: there is no
  conversion rate source yet.
- A replace reserves the new order while the old reservation is still held, which is
  conservative: near a limit a replace can be refused although the net change is small.
- The order manager, not risk, cancels resting orders on a halt, from the `risk.halt/v1`
  event. Risk reports what is still open in the halt's scope as unresolved exposure.
- The equity marks move only when a decision is made. A dedicated day-open mark from the
  ledger would be more exact and can replace them without changing the engine.
- Taking a corrected trade out by booking its opposite restores the quantity exactly. The
  average cost and realised result of the position can differ slightly from a book that
  never saw the wrong trade; the ledger stays the book of record for both.
- The loss limit watch is as fresh as its two triggers: the order manager's pass and risk's
  30 second timer. Between them a resting order can still fill. The watch reads the day's
  opening mark that the last decision left, so on a day with no decision yet the day's loss
  is measured from the equity seen at the last decision.
- A breach is told to other services through `risk.limit/v1`. Until a subscriber is routed
  the events wait in risk's outbox, and people see the limit on the status and on refusals.
