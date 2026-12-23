# 0026. The AI gateway: agents without tools, answers that are checked, and no outside call without a key and a budget

Status: Accepted, 23 December 2026

## Context

Version 3.0 sections 6 and 9 ask for an AI gateway (models, tool authorization, structured
outputs, budget and trace) and a set of agents, each with a purpose, permissions, a
timeout, a budget and a structured output, defended against prompt injection and safe when
a model is down. Rule 3 of this repository says AI proposes and rules decide: AI output is
structured and untrusted, never calculates money and never reaches the order manager.
Acceptance group AT-11 must prove it.

The owner has no AI provider account yet and has approved no spending. The repository is
public. The beta trades in simulation only.

## Decision

- **A new service, `services/assistant` (WP-21),** with its own schema and role. It is added
  to the guard that keeps research, replay and AI code from importing the order manager or
  an adapter.
- **Agents have no tools.** Each agent has a fixed list of read operations. Fixed code
  collects the records before any model is asked; the model receives them as data and
  returns text. There is no step in which a model chooses an action, so an instruction
  hidden in a record, a question or the model's own answer has nothing to operate.
- **It reads as the person asking.** Every read is a GET of a public contract operation
  made with the caller's own token, so an agent sees exactly what that person may see.
  The service never asks for a service token and refuses to answer a service: a service
  that asked would lend the assistant its own reach into every account. The server makes
  a service secret for it as for every service; nothing in the assistant reads it.
- **The answer is untrusted.** It must parse into the agent's structure or the whole answer
  is rejected. Each statement is then checked alone: it may cite only records of this
  run; every word with a digit in it (figure, date, identifier) must be written in a
  record it cites, with numbers compared as numbers; and a statement that promises a
  gain, claims to have acted, says a rule can be set aside, proposes a candidate the
  validator did not attest, or names an agent it may not is withheld and counted. A
  statement with no record behind it carries no figure and is labelled unsourced.
- **A candidate suggestion is not an order.** The orchestrator may point at a candidate
  that is attested, approved, eligible and not expired while nothing is halted. The
  suggestion has no quantity and no price. Acting on it happens on the trade ticket, by
  the person, through the risk service and the Passport like any order.
- **Rules first, model second.** Every agent can write its statements from the records by
  fixed rules. That is the `RULES` provider, the default: no model, no network, no cost.
  The rule-written draft passes the same checks as a model's answer.
- **No outside call without a key and a budget.** An outside model exists only when a
  provider, its key, a monthly budget above zero and both token prices are all set. There
  is no default for any of them. The key is a secret file on the server, never in the
  repository. On the server the assistant is on the private network only, so reaching a
  provider also needs the egress network added in the compose file: one reviewed change.
- **Budget before the call.** The most a call can cost (the bytes sent bound the input
  tokens; the agent's output limit bounds the rest) is reserved against the workspace's
  monthly tokens and the platform's monthly budget in one conditional update each. If
  either does not allow it, no call is made. A call whose outcome is unknown is counted
  at the reserved amount. The provider client does not retry. Cost is exact decimal
  arithmetic, rounded up.
- **A model that fails is a recorded run, not an error.** Unreachable, timed out, declined
  or malformed: the run is stored with its status, its sources and no statements. Nothing
  else in the platform depends on the assistant.
- **Every run is kept** with the hash of the prompt and of the answer, the provider's
  request reference, tokens, cost and the hash of every record read.
- **`platform_spend` has no `tenant_id`.** It is one row per month for the whole platform,
  names no tenant and is how one budget is kept across workspaces. `runs` and
  `tenant_usage` are tenant tables with row-level security.

## Consequences

- The beta has a working assistant with no AI account: it states what the records say and
  nothing more. Turning on a model later changes the wording, not what may be shown.
- The checks are conservative. A true statement can be withheld (a figure the model
  reformatted, a warning that uses the word "ignore"), and the count of withheld
  statements is shown. Figures written out in words are not caught by the figure check.
- The input screening is pattern matching and will miss things. It is the third layer,
  after "no tools" and "checked answers", and nothing rests on it alone.
- A reservation that is never settled (the process died mid-call) stays counted until the
  month ends. The budget errs towards refusing.
- Not built: news and sentiment (needs licensed sources), strategy drafting, allocation
  proposals, drift reports, scheduled runs, an event for each run, and metering by plan.
