# 0077. The guided strategies take their numbers from published conventions

Status: Accepted, 28 December 2026

Changes records 0073 and 0074 for new plans. Plans and autopilots made under rules versions 1 to
4 keep their own strategies, margins and bots.

## Context

The numbers of the two guided strategies were chosen on an exchange's public price files whose
terms cover personal research only (record 0075). No other source in use covers choosing
settings for other people. The owner decided to take the result tables out of records 0073 and
0074 and to set the numbers anew so that they rest on no price file.

## Decision

Rules version `guided-start@5`:

- **Two new templates, every number a long published convention.**
  - *Channel breakout*: buy above the highest high of 55 bars, sell below the lowest low of 20
    bars. These are the channels of the longer system of the Turtle rules of the 1980s.
  - *Long trend*: hold while the 50-bar average is above the 200-bar average. It is the best
    known pair of averages.
  - Both size a purchase by the average true range of 20 bars so that one usual move changes
    the account by 1 percent, which is the unit of the same Turtle rules. As before, sizing only
    ever makes a purchase smaller, and the share in use scales it.
- **Not the whole of the Turtle rules is taken.** They stop a position two average ranges below
  its purchase; that stop is left out, because the limits of a plan need one percentage for
  every holding (record 0074). They buy when the price touches the channel and add up to four
  units to a position; these templates buy once, at the close of the bar, and never add.
- **The stop is 20 percent**, a last line behind the rules' own exit. It replaces the stop
  just named and is no convention: a round figure set by judgement, wider than before and
  fitted to nothing. With it less is held: for 10 percent accepted a quarter of the money, and
  at most three quarters for 30 percent.
- **Nothing was run to choose these numbers**, on any prices. Nothing is claimed for them:
  conventions are old and widely known, which is no reason to expect a gain after costs.
- **But the channel breakout is no stranger to those files.** Its channels of 55 and 20 bars
  at 1 percent per usual move were among the rules tried on Binance's files before (the first
  of the seven sized rules below), and version 4's breakout is the same channels at 0.75
  percent. So its numbers are those of a published convention, no price file was used to set
  them now, and the result of the same rule on those files was known when it was taken; only
  the stop differs. The 50 and 200 bar averages were never run on them.
- **Everything tried before counts.** Whoever chose the conventions had seen the earlier
  results, so a strategy of this version is held against 77 earlier attempts besides the
  plan's own. The check says so in words. A plan of version 4 keeps its 20. The 77 are:
  - 20: the five rules of version 3, each on one of four coins.
  - 5: the same five rules on all coins together.
  - 4 rules without sizing: averages of 20 and 60 bars above one of 150, stop 15 percent;
    averages of 10 and 30 above one of 100, stop 10; the channels of 55 and 20 bars, stop 15;
    the price above its 100-bar average, stop 15.
  - 7 rules sized by movement: the channels of 55 and 20 bars at 1, 0.75 and 0.5 percent per
    usual move; channels of 20 and 10 bars; channels of 55 and 20 above a 150-bar average;
    averages of 20 and 60 above one of 150; averages of 10 and 30 above one of 100. The two
    of version 4 are the second and the last of these.
  - 6: the two of version 4 as its rules made them, for 10, 20 and 30 percent accepted.
  - 22 mixes of the two of version 4 with the three rules that buy a falling price.
  - 4: the two of version 4 on currencies, under two cost models.
  - 9 further looks at the two of version 4: six other assumptions about costs and three
    lengths of history. They are no new rules. They are counted because when unsure, more.
- **The two templates of version 4 stay in the list of templates**, so that plans and bots
  that have them go on. New plans do not use them.
- **Unchanged:** every coin together, the accepted loss setting how much is held, the largest
  order said beforehand, a bot trading exactly what was tested, the research gate, the choice
  that never reads a return, and every order through mandate and risk.

## Consequences

- A plan will pass even more rarely: the margin is that of 79 or 81.
- The long trend needs 200 daily prices before it does anything, so the first part of a test
  is spent waiting, and a market with a short history is tested on little or found too short.
- The measurement on rupee prices is each person's own guided start. What the owner sees in
  their workspace on an exchange's prices stays there (records 0044, 0075).
- The open issue of record 0075 stays open for a person: these numbers rest on no price file,
  but whether settings may ever be chosen on an exchange's prices for other people is not
  settled by this record.
- Acceptance scenario AT-17.16 now counts 81 strategies as tried.
