# 0093. A person starts with one yes and is told the next step

Status: Accepted, 30 December 2026. Adds to the guided start of 0051 and the records after it.
None of their approvals changes.

## Context

Somebody new had to make an account, fill in six risk limits, find the guided start, answer two
questions, wait, and confirm. Until the limits existed every order was refused. Somebody whose
order was refused or whose bot had stopped had to know which page held the reason, and several
reasons were shown as a code.

## Decision

- **Two answers and one confirmation are enough.** The guided start works for a person without an
  account and without limits. The paper account is made when the person asks for the tests. The
  first limits are shown in full beside the rules of the autopilot and are set by the same
  confirmation. Before it, no limit is set and nothing is started.
- **The first limits come from fixed rules on the server** (`suggestRiskLimits`). They follow from
  the amount of money and never use borrowed money. The operation only answers. The limits are set
  by the person, with the ordinary operation, by their role, and only if none exist: the request
  says that it expects version 0. Limits that exist are never replaced by this way.
- **A start that broke off is found again.** `listGuidedStarts` gives a person their own plans, so
  they go on where they left instead of testing twice.
- **One operation says what to do next** (`getNextSteps`). Fixed rules read the records of the
  account and name each thing that waits for a person, in order of urgency, with plain words and a
  place to go. No language model takes part. Web and phone show the same answer: a card on Home
  and a button on every screen.
- **It says when the answer is another person's.** Where the role cannot do a step, the text names
  the role that can.
- **It ends when it is settled.** A tested start waits seven days for its yes. It no longer waits
  when a bot was made from it on any account, also one that was stopped since. After that a new
  start is only offered. "One confirmation" is said only to a person who may give it alone.
- **It never reads silence as good news.** If a service did not answer, `complete` is false and
  the screens say that something could not be checked.
- **It does nothing by itself.** It does not resume a stopped bot, lift a halt, raise a limit or
  send an order again. Those stops exist to protect the person, and an order whose outcome is not
  known is reconciled, never repeated. What runs by itself is what the person confirmed: the
  autopilot, inside its permission.
- **Every check that can refuse an order has a name and a way out in words.** A guard compares the
  list of checks with the words of the web and the phone app.

## Consequences

- In an organisation a trader still cannot set limits or approve their own strategy. They are told
  who can.
- The careful limits are a start and no advice. They bound a loss in part: a price that jumps can
  go past them.
- An easier start does not make a strategy better. Money still stays in cash when no strategy
  passes its tests.
- One answer takes nine reads, or ten while a tested start waits. The apps ask when the screen opens
  and every minute, and after events at most every 15 seconds.
- A new kind of being stuck needs a rule in `next_steps.py`. Until then nothing is said about it.
- Proved by AT-17.24 and AT-17.25 (`tests/acceptance/AT-17/test_easy_start.py`) and by
  `tests/guards/test_refusal_words.py`.
