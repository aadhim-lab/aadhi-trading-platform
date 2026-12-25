# 0055. An ended permission still lets a bot sell what it holds

Status: Accepted

## Context

A bot acts under a mandate with an end date, 30 days for a guided start. Until now risk refused
every order of the bot from that moment, sells and a new stop loss included, and the first
refusal halted the bot. What it held then stayed without protection until a person sold it. The
end date is there to take risk away, and it kept risk in place. All of this is simulated money.

## Decision

- **The end date never holds back an order that only reduces the position.** Risk uses the strict
  rule of record 0049: the order goes against the position and, with everything already open on
  the same side, is no larger than it. That holds for the decision and for the recheck just
  before sending. The account, instrument, strategy version, venue, mode and hours of the mandate
  still bind the order, and so do halts and every other check. Any order that could add exposure
  is refused as `EXPIRED`, as before. The decision records what it saw, `ended, only reduces the
  position`, and the monitoring counts every other approval after an end as a defect.
- **The bot goes on, for selling only.** It asks risk for the end date of its mandate once, since
  the terms never change. From that date it stands by as in record 0051: resting buys are
  cancelled, new ones are left out, `stand_by_reason` says why, and it sells by its own rules. A
  buy refused because the date passed during a pass no longer halts it.
- **An exit is carried through.** Review of this record found that a bot with a stop loss never
  sold by its exit rule: the resting stop already spoke for everything held, so the sale was left
  out and the next candle put the stop back. Now the stop is cancelled first and the sale goes
  once the venue confirmed that and risk knows it; the plan waits for it. The book remembers an
  exit until nothing is held, because a rule may ask for it on one candle only.
- **A stop and a take-profit never rest together.** Each would sell everything, so both could
  fill. The stop rests in the market, and the target is compared with the close of each candle.
- **Withdrawing is different.** A person who withdraws a mandate says that the bot may do nothing.
  Risk then refuses everything, as before, and the bot halts. The apps say so before the person
  confirms. Someone who wants the bot to go on selling waits for the end date or, for an
  autopilot, turns it off.
- **The bot does not sell because the date came.** Selling everything at the end can turn a small
  loss into a certain one at a bad moment. Whether to offer it is the owner's decision.

## Consequences

- A bot whose rules have no exit and no stop loss keeps what it holds until a person sells it.
- A backtest fills a take-profit inside a candle, and a running bot with both sells after a
  candle closed at or above the target. A price that only touched the target does not sell.
- Risk knows positions per account, not per bot. The bot's own book keeps it from selling more
  than it bought; risk keeps the order from being larger than the account's position.
- The hours in a mandate (`time_windows`) still hold back sells outside them. They are the
  person's own choice and come back the next day; no guided start sets any.
- No account notice is opened when the date comes, because the bot has not stopped. The apps show
  the reason with the bot.
