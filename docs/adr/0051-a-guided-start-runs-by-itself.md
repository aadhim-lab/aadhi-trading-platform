# 0051. A guided start runs by itself after one confirmation

Status: Accepted

## Context

The product must run by itself. Version 3.0 defines that mode as "Autonomous": a mandate that
a person authorised beforehand, that is bounded and can be revoked (V3-01.10), with safe
adaptation: only pre-approved versions, inside the mandate, and degradation leads to a pause
and never to more risk (V3-09.25). Record 0047 stopped one step short. It proposes one
strategy, the person starts one bot, and nobody looks again whether the reasons still hold.
All of this is about simulated money. Nothing here opens a way to a real order.

## Decision

- **One confirmation, by the person's own acts.** With one yes the person approves every
  candidate version whose test ran, proposes and approves one mandate for all of them (the
  plan's capital and loss limit), turns the autopilot on (`turnOnGuidedAutopilot`) and creates
  and starts one bot for each version. These are the operations that exist already. The
  autopilot itself approves nothing, creates nothing, starts nothing and resumes nothing.
  In an organisation a second person approves versions, so the one confirmation is offered in
  personal workspaces only.
- **A daily check by the same rules.** The research service repeats the plan's own tests once
  a day on newer prices, with nobody signed in. It names the one strategy whose bot may buy,
  or none. A strategy keeps its place while it still passes, so that small differences do not
  cause trades and costs. When it fails, the passing one that fell least takes over; the
  choice never reads a return. A repeat is stored on the plan only: it is no attempt at the
  strategy and no evidence for an approval.
- **The order manager asks; it is not told.** On every pass a bot of a plan asks for the name
  (`getGuidedSelection`, service callers only). It may buy only if the autopilot is on, the
  name has not lapsed, the name is its own version, and no other bot of the plan holds
  anything or has an order waiting. In every other case, and when there is no answer, it
  stands by: its resting buy orders are cancelled, the reason is kept on the bot
  (`stand_by_reason`), and it only sells what it holds, by its own rules. While research
  gives no answer at all it decides nothing, as before this record: only sell orders that
  already rest in the market work, until research is back. So the autopilot
  can take buying away and can never add an order. Mandate, risk checks, halts and records
  bind each order as before.
- **Silence ends buying.** A check that could not be completed is neither a pass nor a
  failure. It is tried again after six hours and does not extend the name, which lapses three
  days after the last completed check. The permission ends after the plan's 30 days. Going on
  needs a new guided start and a new yes.
- **Off is final.** Whoever may see the plan can turn it off, and that wins over a check under
  way. Turning off does not sell: each bot still sells by its own rules, and the person can
  stop it.
- **Cash is the usual state.** With nothing passing, nothing is bought. The person may allow
  practice when they turn it on. Then the strategy that fell least trades simulated money
  while none passes. The plan shows it as practice, the approval records it, and the bots'
  names say that practice is allowed.
- **A bot that stops by itself is reported.** Control opens an account notice (`BOT_STOPPED`)
  when a bot halts or fails, and closes it when a person acts on the bot. No bot resumes by
  itself.

## Consequences

- Many looks at the same rules make a pass by luck likelier. The number of checks is shown
  with that sentence. A stricter rule for repeated looks would be a new rules version.
- On generated prices, which hold no pattern, the honest result is usually a month in cash.
- A strategy named today enters at its own next signal, not at once. A bot that a person
  stopped while it held something keeps the others from buying until that is sold.
- Prices that the service itself may not read, such as those licensed for one person's own
  use, cannot be checked. Such a plan stops buying after three days.
- One bot set up from a guided start without the autopilot, as in record 0047, is not checked
  daily. This record adds the watching that 0047 left out and changes nothing else in it.
- An event that ends a bot's reasons was considered and not taken: a lost event would leave a
  bot buying, while a missing answer stops it.
- Futures and options are not part of it.
