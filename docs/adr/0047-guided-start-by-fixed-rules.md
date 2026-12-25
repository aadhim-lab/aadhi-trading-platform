# 0047. A guided start chooses by fixed rules and approves nothing

Status: Accepted

## Context

A person new to trading cannot pick a strategy, set a stop or size a mandate, and should not
have to. They can say two things: how much simulated money a bot may use, and how much of it
they accept to lose. Everything else must be decided for them, which is exactly where a
product is tempted to pick whatever looked best in a backtest and call it a recommendation.
No one can promise a profit, and version 3.0 forbids implying one (sections 8.2 and 25.1:
same data, fees, budget and window for every candidate; all candidates reported; allocate
nothing if nothing clears the gate).

## Decision

- **Two inputs.** `planGuidedStart` takes an amount and an accepted loss in percent, and
  optionally one market. The rules, `guided-start@1`, live in
  `services/research/src/aadhi_research/guided/rules.py`, are fixed before any result is
  seen and carry a version. Changing a number is a new version.
- **Limits from the accepted loss.** The accepted loss is returned in money. Half of it is
  the stop of every candidate (it limits one position) and half is the mandate's limit on
  closed losses (after it the bot can buy no more). Together they aim at the accepted loss.
  The answer says that this is an aim and not a guarantee.
  The mandate's capital is the amount; the bot's own budget is the amount divided by 1.05,
  because risk counts a market order at the worst price its collar allows (5 percent unless
  the account's policy says otherwise) and a buy of the whole budget must still fit. An
  amount so small that the loss limit rounds to zero is refused.
- **A fixed list of candidates.** One named instrument per market on the simulated venue
  (BTC/INR for crypto spot, the broad market ETF for shares) and three templates that sell
  at a stop (trend, breakout, mean reversion). Each candidate is its template with only the
  stop changed. Derivatives are not offered.
- **The same test for each.** One walk-forward backtest per candidate with the person's
  amount, three years of daily candles, five steps and the market's cost model, through the
  strategy registry and the backtest service as they are. The held-out period is never read
  or locked. A person's guided starts share one strategy per template and instrument, so a
  repeat counts as a further attempt at the same rules and shows as one.
- **Suitable is narrow, and the choice never reads a return.** A candidate is suitable only
  if its test ran, it passed the research gate, and its largest out-of-sample fall was within
  the accepted loss. Among suitable candidates the one that fell least is named. A property
  test holds that changing only returns never changes the choice.
- **None is an answer.** When no candidate is suitable the outcome is `NONE_SUITABLE`, said
  first, with every candidate and every failed check shown. The plan then also names the
  tested candidate that fell least as a practice candidate. A client may offer it only as a
  practice run with simulated money, chosen by the person and labelled as not having passed.
- **It proposes only.** The service approves no version, proposes no mandate and creates no
  bot. Those stay the person's own acts through the existing operations, so the rule that a
  bot runs only an approved version (record 0025, V3-08.07), the risk service, the mandate
  and the halts are untouched. In an organisation the approvals still need a second person.

## Consequences

- On generated prices, which hold no pattern, the honest outcome is usually that nothing
  passed. That is shown as it is.
- A plan is kept with every candidate (`guided_starts`), also when nothing was named.
- The tests of a plan run one after another in the service process and take seconds. A plan
  cut off by a restart reads as failed after 30 minutes; the person starts again.
- Watching a running bot and pausing it when its reasons no longer hold is not part of this
  record. Real exchange prices for the crypto market came with rules version 2 (record 0053).
