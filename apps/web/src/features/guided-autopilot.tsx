"use client";

import type { Schemas } from "@aadhi/contracts";
import { Decimal } from "@aadhi/sdk";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { CheckboxField } from "@/components/ui/field";
import { MoneyText } from "@/components/ui/money";
import { Failure, FormError, Loading } from "@/components/ui/states";
import { isProblem, useIdempotencyKey } from "@/lib/api";
import { BOT_STATE } from "@/lib/copy";
import { formatDateTime, formatDay, formatPercent } from "@/lib/format";
import { GUIDED_NOTE, neverStarted, useBots, useStartAutopilot, useStrategyVersions, useTurnOffAutopilot } from "@/lib/queries";
import { StartLimitsNote, useStartLimits } from "./careful-limits";
import { BOT_TONE } from "./home";
import { Notice } from "./trade";

type Plan = Schemas["GuidedStartPlan"];
type Candidate = Schemas["GuidedStartCandidate"];
type Account = Schemas["Account"];
type Pilot = Schemas["GuidedAutopilot"];

const AUTOPILOT_NOTE = "Approved for the autopilot. It lets these rules buy only while they pass their test.";
const AUTOPILOT_PRACTICE_NOTE = "Approved for the autopilot, with practice allowed: these rules may also buy simulated money while they do not pass their test.";

export function daysAhead(days: number): string {
  return new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 10);
}

/** Everything a strategy trades together. A plan from before rules version 4 names one instrument only. */
export function traded(candidate: Candidate): string[] {
  return candidate.instrument_ids?.length ? candidate.instrument_ids : [candidate.instrument_id];
}

/**
 * The strategies whose bots can ask for an order above the account's limit on one order. Risk
 * would refuse those orders, so it is said before anything is turned on. No limit is changed here.
 */
export function aboveOrderLimit(candidates: Candidate[], limit: Schemas["Money"] | undefined): Schemas["Money"] | null {
  if (!limit) return null;
  let largest: Schemas["Money"] | null = null;
  for (const { largest_order: order } of candidates) {
    if (!order || order.currency !== limit.currency) continue;
    if (largest === null || Decimal.from(order.amount).compare(largest.amount) > 0) largest = order;
  }
  return largest !== null && Decimal.from(largest.amount).compare(limit.amount) > 0 ? largest : null;
}

/** What to do about it, in the words of the Risk screen. */
export function OrderLimitNotice({ order, limit }: { order: Schemas["Money"]; limit: Schemas["Money"] }) {
  return (
    <Notice>
      <p>
        This account allows a single order of at most <MoneyText value={limit} />. A bot of this plan can ask for an order of about <MoneyText value={order} />, and the risk check would refuse
        it. Raise “Largest single order” to at least that, or make a guided start with a smaller amount. The guided start does not change limits that are already set.
      </p>
      <Link href="/risk" className="font-medium text-accent-text hover:underline">
        Change limits on the Risk screen
      </Link>
    </Notice>
  );
}

/** Only a strategy whose test ran can ever be named, so only those get a bot. */
export function mayBeNamed(plan: Plan): Candidate[] {
  return plan.candidates.filter((item) => item.backtest_id);
}

/**
 * The plan running by itself: before it is on, the one confirmation; afterwards what it does
 * now, what it changed and why, and the way to turn it off.
 */
export function Autopilot({ plan, account }: { plan: Plan; account: Account }) {
  const start = useStartAutopilot();
  const { keyFor, reset } = useIdempotencyKey();
  const limitsKey = useIdempotencyKey();
  const candidates = mayBeNamed(plan);

  function run(allowPractice: boolean, first: Schemas["RiskLimits"] | null) {
    const mandate: Schemas["MandateCreate"] = {
      account_id: account.account_id,
      strategy_version_ids: candidates.map((item) => item.strategy_version_id),
      instrument_ids: [...new Set(candidates.flatMap(traded))],
      mode: "PAPER",
      max_capital: plan.limits.capital,
      max_loss: plan.limits.loss_limit,
      expires_at: `${daysAhead(plan.limits.permission_days)}T23:59:59Z`,
    };
    const runs = candidates.map((item) => ({
      specHash: item.spec_hash,
      note: allowPractice ? AUTOPILOT_PRACTICE_NOTE : item.suitable ? GUIDED_NOTE : AUTOPILOT_NOTE,
      bot: {
        name: `Autopilot${allowPractice ? ", practice allowed" : ""}: ${item.title.split(":")[0]} on ${item.symbol}`.slice(0, 80),
        account_id: account.account_id,
        strategy_version_id: item.strategy_version_id,
        instrument_ids: traded(item),
        schedule: { kind: item.market === "SHARES" ? ("MARKET_HOURS" as const) : ("CONTINUOUS" as const), timezone: "Asia/Kolkata" },
        parameters: { capital: plan.limits.bot_capital },
      },
    }));
    const whole = { plan: plan.guided_start_id, allowPractice, mandate, runs };
    start.mutate(
      {
        // Outside `whole`: once the limits are set, the other steps must still carry the same keys.
        firstLimits: first && { limits: first, key: limitsKey.keyFor({ account: account.account_id, first }) },
        planId: plan.guided_start_id, allowPractice, mandate, runs, key: keyFor(whole),
      },
      {
        // The next press reads what exists and carries on from there, so a refusal is asked afresh.
        onError(error) {
          if (!isProblem(error) || error.status >= 500) return;
          reset();
          limitsKey.reset();
        },
      },
    );
  }

  const problem = (
    <>
      <FormError error={start.error} />
      {start.isError ? <p className="text-fg-muted">Steps already done are kept. Press the button again to carry on from where it stopped.</p> : null}
      {start.data && start.data.notStarted.length > 0 ? <FormError error={start.data.notStarted[0]} /> : null}
    </>
  );
  return plan.autopilot ? (
    <Running plan={plan} pilot={plan.autopilot} account={account} busy={start.isPending} problem={problem} onFinish={() => run(plan.autopilot!.allow_practice, null)} />
  ) : (
    <Consent plan={plan} candidates={candidates} account={account} busy={start.isPending} problem={problem} onConfirm={run} />
  );
}

function Consent({
  plan, candidates, account, busy, problem, onConfirm,
}: {
  plan: Plan; candidates: Candidate[]; account: Account; busy: boolean; problem: React.ReactNode; onConfirm: (allowPractice: boolean, first: Schemas["RiskLimits"] | null) => void;
}) {
  const [practice, setPractice] = useState(false);
  const [agreed, setAgreed] = useState(false);
  const limits = useStartLimits(account, plan.limits.capital);
  const { policy } = limits;
  const rules = useStrategyVersions(candidates.map((item) => item.strategy_version_id));
  if (candidates.length === 0) return null;

  // The person agrees to rules they can read, inside limits that are known. Until both have loaded there is nothing to agree to.
  const unread = rules.find((item) => item.isError && item.data === undefined);
  const failed = unread ? { query: unread, what: "the rules in words" } : policy.isError && policy.data === undefined ? { query: policy, what: "the risk limits" } : null;
  if (failed) {
    return (
      <Card title="Let it run by itself">
        <Failure error={failed.query.error} onRetry={() => void failed.query.refetch()} what={failed.what} />
        <p className="px-4 pb-4 text-sm text-fg-muted">It cannot be started until this has loaded. Nothing has been started.</p>
      </Card>
    );
  }
  if (limits.pending || rules.some((item) => item.isPending)) return <Loading rows={5} label="Loading the rules and the risk limits" />;
  const tooLarge = aboveOrderLimit(candidates, limits.limits?.max_order_notional);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (agreed && !limits.blocked) onConfirm(practice, limits.first?.limits ?? null);
  }

  return (
    <form onSubmit={submit} noValidate>
      <Card title="Let it run by itself" aside={<SimulatedBadge />}>
        <div className="space-y-4 text-sm">
          <p>You confirm once. After that the platform does the rest for {plan.limits.permission_days} days, also when this page is closed:</p>
          <ul className="list-disc space-y-1 pl-5">
            <li>Every day it repeats the tests on newer prices. Fixed rules name the one strategy that may buy, or none.</li>
            <li>The bot of that strategy buys and sells by its own rules. Every order still passes the risk check.</li>
            <li>When a strategy stops passing, its bot stops buying and only sells what it holds.</li>
            <li>When no strategy passes, or a daily check is overdue, nothing is bought and the money stays in cash. That is a normal outcome.</li>
          </ul>
          <details className="rounded-lg border border-line p-3">
            <summary className="cursor-pointer font-medium">The rules you approve ({candidates.length})</summary>
            <ul aria-label="Rules you approve" className="mt-3 space-y-3">
              {candidates.map((item, at) => (
                <li key={item.candidate_id}>
                  <p className="font-medium">
                    {item.title} on {item.symbol}
                  </p>
                  <p className="mt-1">{rules[at]?.data?.summary}</p>
                  <p className="mt-1 text-fg-muted">{item.risks.join(" ")}</p>
                  <Link href={`/strategies/${item.strategy_id}`} className="font-medium text-accent-text hover:underline">
                    See the evidence
                  </Link>
                </li>
              ))}
            </ul>
          </details>
          <CheckboxField
            label="Also trade while no strategy passes, as practice"
            hint="Then the strategy that fell least trades simulated money although it did not pass its test. Its bots carry “practice allowed” in their name."
            checked={practice}
            onChange={(event) => setPractice(event.target.checked)}
          />
          <p>
            All bots together may use at most <MoneyText value={plan.limits.capital} />, and buy no more once closed trades have lost <MoneyText value={plan.limits.loss_limit} />. You can turn it off,
            stop a bot, withdraw the permission or use the emergency stop at any time.
          </p>
          <StartLimitsNote start={limits} />
          {tooLarge ? <OrderLimitNotice order={tooLarge} limit={limits.limits!.max_order_notional} /> : null}
          <CheckboxField
            label="I approve these rules as my own review, not an independent one, and let the platform trade simulated money inside these limits by itself"
            hint="It does not ask before each order. It can lose money, up to and beyond the loss you accept if a price jumps."
            checked={agreed}
            onChange={(event) => setAgreed(event.target.checked)}
          />
          {problem}
          <Button type="submit" variant="primary" className="w-full" busy={busy} disabled={!agreed || limits.blocked}>
            Turn on the autopilot
          </Button>
        </div>
      </Card>
    </form>
  );
}

function Running({
  plan, pilot, account, busy, problem, onFinish,
}: {
  plan: Plan; pilot: Pilot; account: Account; busy: boolean; problem: React.ReactNode; onFinish: () => void;
}) {
  const bots = useBots(account.account_id);
  const off = useTurnOffAutopilot();
  const { keyFor } = useIdempotencyKey();
  const [asking, setAsking] = useState(false);
  const on = pilot.status === "ON";
  const title = (id: string | null | undefined) => {
    const found = plan.candidates.find((item) => item.candidate_id === id);
    return found ? `${found.title} on ${found.symbol}` : null;
  };
  const mine = bots.data?.filter((bot) => bot.guided_start_id === plan.guided_start_id);
  const unfinished = on && mine !== undefined && (mine.length < mayBeNamed(plan).length || mine.some(neverStarted));
  const lateCheck = pilot.last_tried_at && pilot.last_tried_at !== pilot.last_checked_at;
  return (
    <Card title="Autopilot" aside={<SimulatedBadge />}>
      <div className="space-y-4 text-sm">
        <div role="status" className="space-y-1">
          <p className="flex flex-wrap items-center gap-2">
            <Badge tone={on ? "accent" : "neutral"}>{on ? "On" : "Off"}</Badge>
            {pilot.practice ? <Badge tone="warning">Practice</Badge> : null}
            <span className="font-medium">{on ? (title(pilot.selected_candidate_id) ?? "Waiting in cash") : "It buys nothing more"}</span>
          </p>
          <p>{pilot.plain}</p>
        </div>
        {unfinished || busy ? (
          <Notice>
            <p>The setup is not finished: not every strategy has a running bot yet.</p>
            {problem}
            <Button variant="primary" busy={busy} onClick={onFinish}>
              Finish the setup
            </Button>
          </Notice>
        ) : null}
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-4">
          <Fact label="Last completed check">{formatDateTime(pilot.last_checked_at ?? plan.finished_at ?? pilot.turned_on_at)}</Fact>
          <Fact label="Daily checks so far">{pilot.checks_made}</Fact>
          {on ? <Fact label="Buying ends without a check by">{formatDateTime(pilot.valid_until)}</Fact> : null}
          <Fact label={on ? "Permission ends" : "Turned off"}>{formatDateTime(on ? pilot.ends_at : (pilot.turned_off_at ?? pilot.ends_at))}</Fact>
        </dl>
        {on && lateCheck ? <p className="text-warning">The last check, at {formatDateTime(pilot.last_tried_at!)}, could not be completed. It is tried again every six hours.</p> : null}
        <p className="text-xs text-fg-muted">The more often tests are repeated, the likelier one passes by luck. A pass is not a forecast of profit.</p>
        <section aria-label="Bots of the autopilot">
          <h3 className="mb-1 font-semibold">Its bots</h3>
          {bots.isError ? (
            <Failure error={bots.error} onRetry={() => void bots.refetch()} what="the bots" />
          ) : !mine ? (
            <Loading rows={2} label="Loading the bots" />
          ) : mine.length === 0 ? (
            <p className="text-fg-muted">None on this account. They may be on another account; choose it at the top of the page.</p>
          ) : (
            <ul className="divide-y divide-line">
              {mine.map((bot) => (
                <li key={bot.bot_id} className="py-2">
                  <p className="flex flex-wrap items-center gap-2">
                    <Link href={`/bots/${bot.bot_id}`} className="font-medium text-accent-text hover:underline">
                      {bot.name}
                    </Link>
                    <Badge tone={BOT_TONE[bot.state]}>{BOT_STATE[bot.state]}</Badge>
                  </p>
                  {(bot.stand_by_reason ?? bot.state_reason) ? <p className="text-fg-muted">{bot.stand_by_reason ?? bot.state_reason}</p> : null}
                </li>
              ))}
            </ul>
          )}
        </section>
        {pilot.results.length > 0 ? (
          <section aria-label="The last daily check">
            <h3 className="mb-1 font-semibold">The last daily check</h3>
            <ul className="divide-y divide-line">
              {pilot.results.map((item) => (
                <li key={item.candidate_id} className="py-2">
                  <p className="flex flex-wrap items-center gap-2 font-medium">
                    {title(item.candidate_id)}
                    <Badge tone={item.suitable ? "accent" : "neutral"}>{item.suitable === null || item.suitable === undefined ? "Not known" : item.suitable ? "Passed" : "Did not pass"}</Badge>
                  </p>
                  <p className="text-fg-muted">
                    {item.plain}
                    {item.worst_fall_pct ? ` Largest fall in the test: ${formatPercent(item.worst_fall_pct)}.` : ""}
                    {item.tested_to ? ` Tested up to ${formatDay(item.tested_to.slice(0, 10))}.` : ""}
                  </p>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
        <section aria-label="What it changed">
          <h3 className="mb-1 font-semibold">What it changed, newest first</h3>
          <ol className="space-y-2">
            {pilot.changes.map((item, at) => (
              <li key={`${item.at}-${at}`} className="border-l-2 border-line pl-3">
                <span className="num text-xs text-fg-muted">{formatDateTime(item.at)}</span>
                <p>{item.plain}</p>
              </li>
            ))}
          </ol>
        </section>
        <FormError error={off.error} />
        {!on ? null : asking ? (
          <Notice>
            <p>It cannot be turned on again for this guided start. Its bots buy nothing more and still sell what they hold by their own rules.</p>
            <span className="flex flex-wrap gap-2">
              <Button variant="danger" busy={off.isPending} onClick={() => off.mutate({ planId: plan.guided_start_id, key: keyFor("off") })}>
                Turn it off for good
              </Button>
              <Button onClick={() => setAsking(false)}>Keep it on</Button>
            </span>
          </Notice>
        ) : (
          <Button onClick={() => setAsking(true)}>Turn off the autopilot</Button>
        )}
      </div>
    </Card>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-fg-muted">{label}</dt>
      <dd className="num font-medium">{children}</dd>
    </div>
  );
}
