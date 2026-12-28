# 0066. An alternative to a decision cannot use hindsight

Status: Accepted

## Context

Section 27.3 of Version 3.0 asks for two kinds of replay. Evidence replay (built for the beta)
re-runs a recorded decision to check it. Counterfactual replay (V3-27.12) asks what another choice
would have decided. The danger of the second is that the person asking already knows what the price
did. If they could type in a price or a better forecast, the answer would repeat what they know now
as if somebody could have known it then.

## Decision

- **An alternative can only be what the person could have chosen, or less trust.** It is doing
  nothing, another quantity, the other side, a lower confidence, or a part of the expected move.
  The request has no field for a price, a size shown, a cost, a rule or a forecast, and a confidence
  above the recorded one is refused.
- **The record is checked first.** The evidence replay runs before the alternative. If the record is
  altered, incomplete, or does not reproduce, the answer is UNVERIFIABLE with the reason and no
  figure.
- **Same rules, same costs, same moment.** The versions named in the record decide, as of the time
  of the original decision.
- **A refused alternative expects zero.** It is neither a missed gain nor an avoided loss.
- **Status keeps one meaning.** It says what was found about the record. MATCHED on a counterfactual
  replay means that the record was reproduced, so that the alternative could be worked out. This
  also keeps the contract compatible with older apps.
- **Three places, never mixed.** The estimate is in the hypothetical result, with its own label, the
  range of the forecast after costs, how much of the size shown it needed, and a list of what it
  leaves out. That list is part of the answer and every screen shows it.
- **An alternative is named by its content.** Its SHA-256 is in the answer. A caller that fixed its
  alternative beforehand can send the hash, and a different alternative is refused.

## Consequences

- It does not say what the market did afterwards, and there is no figure for that. Comparing with
  later prices would need a source of prices that replay deliberately does not have.
- The risk check, the cash and the holdings of the moment are not run again. The record names the
  risk decision but does not hold the state of the account.
- Orders placed by hand and by bots are not assessed opportunities and have no forecast. An
  alternative to them is UNVERIFIABLE.
- Replay still has no client for orders, risk, venues or market data.
