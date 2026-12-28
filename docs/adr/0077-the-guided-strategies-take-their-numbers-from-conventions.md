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
  - *Long trend*: hold while the 50-bar average is above the 200-bar average. It is the oldest
    pair of averages in general use.
  - Both size a purchase by the average true range of 20 bars so that one usual move changes
    the account by 1 percent, which is the unit of the same Turtle rules. As before, sizing only
    ever makes a purchase smaller, and the share in use scales it.
- **The stop is 20 percent**, a last line behind the rules' own exit. No convention gives a
  percentage for it, so it is a round figure set by judgement, wider than before and fitted to
  nothing. With it less is held: for 10 percent accepted a quarter of the money, and at most
  three quarters for 30 percent.
- **Nothing was run to choose these numbers**, on any prices. Nothing is claimed for them:
  conventions are old and widely known, which is no reason to expect a gain after costs.
- **Everything tried before counts.** Whoever chose the conventions had seen the earlier
  results, so a strategy of this version is held against 58 earlier attempts besides the
  plan's own: 20 of version 3, 8 breakout and trend rules compared for version 4, 22 mixes,
  4 runs on currencies and 4 further looks at the two of version 4. The check says so in
  words. A plan of version 4 keeps its 20.
- **The two templates of version 4 stay in the list of templates**, so that plans and bots
  that have them go on. New plans do not use them.
- **Unchanged:** every coin together, the accepted loss setting how much is held, the largest
  order said beforehand, a bot trading exactly what was tested, the research gate, the choice
  that never reads a return, and every order through mandate and risk.

## Consequences

- A plan will pass even more rarely: the margin is that of 60 or 62.
- The long trend needs 200 daily prices before it does anything, so the first part of a test
  is spent waiting, and a market with a short history is tested on little or found too short.
- The measurement on rupee prices is each person's own guided start. What the owner sees in
  their workspace on an exchange's prices stays there (records 0044, 0075).
- The open issue of record 0075 stays open for a person: these numbers rest on no price file,
  but whether settings may ever be chosen on an exchange's prices for other people is not
  settled by this record.
- Acceptance scenario AT-17.16 now counts 62 strategies as tried.
