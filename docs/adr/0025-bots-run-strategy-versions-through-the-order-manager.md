# 0025. Bots run strategy versions through the order manager

Status: Accepted

## Context

A bot must run a strategy on the server without a person present, for hours or weeks. That is
where automated trading products most often hurt their users: a bot that orders twice after a
restart, keeps buying after its permission was withdrawn, trades on stale prices, or quietly
uses the whole account. The platform already has the pieces that prevent this for an order
placed by hand: the independent risk service, mandates, the signed Passport record and an
order manager that never resends an order whose outcome is unknown. A bot has to be bound by
exactly those pieces and must not get a second, easier path.

Rule bots (grid, DCA, trend and the like) have no price forecast and no confidence. The
opportunity validator (VORO) abstains without them, by design.

## Decision

- **The bot runtime lives in the order manager** (`services/oms`, `bots/`). It has no access
  to the venue. Every order is created with `Oms.create(..., origin=Origin(...))` and taken
  through `Oms.process`, so the intent risk checks names the bot, the strategy version and
  the mandate, and risk refuses it unless an approved mandate covers exactly that.
- **No invented evidence.** A rule bot's order is not sent through VORO with made-up numbers.
  The runtime records a `CANDIDATE_ADMITTED` event under the policy `bot-rules@1`, naming the
  strategy version and carrying no model claim. The Passport accepts such a candidate from
  the order manager only when it carries none (its own rule, in `services/passport`).
- **The same interpreter as the backtester.** The runtime imports the strategy package of the
  research service (`aadhi_research.strategy`) as a library and feeds it closed candles one
  at a time, as the backtest engine does. Record 0001 says a service never imports another
  service; this is the second exception after replay, for the same reason: two copies of the
  rules would drift, and a bot must do what its backtest did. Nothing is called across the
  import at run time except pure functions. The frozen specification is copied into the bot
  with its hash when the bot is created, and checked against the registry before each decision.
- **Decide once, order once.** A bot decides once per closed candle. The plan, including
  every client order ID, decision ID and candidate ID, is written in the same transaction
  that marks the candle as decided, before any order exists. A pass that stops half way is
  finished from that plan; the order manager's own idempotency on the client order ID does
  the rest.
- **A bot has its own book.** It is given a capital and sizes on its own cash and holdings
  only. The book is built from the fills the order manager recorded, each once. Market buys
  are sized half a percent above the last close so that a moving price does not overdraw it.
- **Fail closed, and stay stopped.** No answer from risk, research, prices or the Passport
  means no decision. A halt, a suspended strategy, a refused mandate, five refusals in a row
  or a refused record move the bot to `HALTED`; three failed passes to `ERROR`. Only a person
  resumes or restarts it. Candles that are too old or still forming are not acted on.
- **Stop cancels, it does not sell.** Stopping takes the bot's resting orders out of the
  market and keeps its holdings.

## Consequences

- A bot can do nothing an order placed by hand could not do, and less: it is bound by its
  capital and its mandate as well as the account's limits.
- A bot's behaviour matches its backtest in the rules, not in the fills: the simulated venue
  fills at its quotes, the backtester at the next candle with its cost model. Results will
  differ, and neither is a forecast.
- Passes that place no order are stored in `bot_runs`, one per candle; they are not written
  to the Passport, which holds the records of orders. A refusal by risk is in the Passport
  because risk signs it.
- The schedule knows the regular Indian cash session but not exchange holidays. The
  instrument calendar of the data service should replace it when it exists.
- The scheduler is a loop in the service process with a row lock and a lease per bot. It is
  correct with more than one replica but was sized for the single beta server.
- The order manager now depends on the research package being installed with it.
