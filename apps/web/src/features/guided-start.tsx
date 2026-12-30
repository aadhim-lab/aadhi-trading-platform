"use client";

import type { Schemas } from "@aadhi/contracts";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Decimal } from "@aadhi/sdk";
import { useState, type FormEvent } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { CheckboxField, TextField } from "@/components/ui/field";
import { MoneyText, PnlText } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Failure, FormError, Loading } from "@/components/ui/states";
import { isProblem, useIdempotencyKey } from "@/lib/api";
import { copy } from "@/lib/copy";
import { formatDateTime, formatDay, formatPercent, isPositiveDecimal, plainDecimal } from "@/lib/format";
import { useCreateAccount, useCreateGuidedStart, useGuidedStart, useGuidedStarts, useMe, useStartGuidedBot, useStrategy, useStrategyVersion } from "@/lib/queries";
import { canCreateAccounts, canTrade } from "@/lib/roles";
import { StartLimitsNote, useStartLimits } from "./careful-limits";
import { EvidenceCard } from "./evidence-card";
import { aboveOrderLimit, Autopilot, daysAhead, mayBeNamed, OrderLimitNotice, traded } from "./guided-autopilot";
import { Notice } from "./trade";

type Plan = Schemas["GuidedStartPlan"];
type Candidate = Schemas["GuidedStartCandidate"];
type Account = Schemas["Account"];

/** The loss a person can choose. The server turns the choice into money and limits. */
const LOSSES = [
  { pct: "5", label: "Small: up to 5% of the amount" },
  { pct: "10", label: "Medium: up to 10% of the amount" },
  { pct: "20", label: "Larger: up to 20% of the amount" },
] as const;

const MARKET: Record<Schemas["GuidedMarket"], string> = { CRYPTO_SPOT: "Crypto", SHARES: "Shares and ETFs" };

export function GuidedStartScreen({ planId }: { planId: string | null }) {
  const { account, accounts, isLoading, error, retry } = useAccount();
  const me = useMe();
  const roles = me.data?.membership.roles ?? [];
  return (
    <>
      <PageHeader title={copy.guidedStart}>
        <span>Say how much to use and how much you can accept to lose. The system tests strategies, sets the limits and can then run by itself with simulated money.</span>
        <Link href="/guide" className="font-medium text-accent-text hover:underline">
          How it works
        </Link>
      </PageHeader>
      {isLoading || me.isPending ? (
        <Loading rows={5} label="Loading the guided start" />
      ) : error ? (
        <Failure error={error} onRetry={retry} what="accounts" />
      ) : !canTrade(roles) ? (
        <Notice>Your role can see bots but not start them.</Notice>
      ) : !homeFor(account, accounts) && !canCreateAccounts(roles) ? (
        <Notice>A guided start needs a paper account in rupees, and your role cannot make one. Ask a workspace administrator for one.</Notice>
      ) : !planId ? (
        <>
          <EarlierStart />
          <StartForm home={homeFor(account, accounts)} current={account} />
        </>
      ) : account && usable(account) ? (
        <PlanView key={planId} planId={planId} account={account} personal={roles.includes("RETAIL_TRADER")} />
      ) : (
        <OtherAccount home={homeFor(account, accounts)} />
      )}
    </>
  );
}

/** A guided start runs in rupees on simulated money, so only such an account can hold it. */
const usable = (account: Account): boolean => account.kind === "PAPER" && account.base_currency === "INR" && account.status !== "CLOSED";

/** The account a guided start runs on: the one on screen, else another that fits, else none yet. */
function homeFor(current: Account | null, accounts: readonly Account[] | undefined): Account | null {
  return current && usable(current) ? current : (accounts?.find(usable) ?? null);
}

const FIRST_ACCOUNT_NAME = "My paper account";
/** Simulated money a first account starts with, more when the person wants to use more. */
const FIRST_CASH = "1000000";

function OtherAccount({ home }: { home: Account | null }) {
  const { select } = useAccount();
  return (
    <Notice>
      <p>A guided start runs on a paper account in rupees, which holds simulated money. The account chosen at the top of the page is not one.</p>
      {home ? (
        <Button variant="primary" onClick={() => select(home.account_id)}>
          Use {home.name}
        </Button>
      ) : (
        <Link href="/start" className="font-medium text-accent-text hover:underline">
          Make a new guided start, which creates one
        </Link>
      )}
    </Notice>
  );
}

/** A start that was left before its yes, or that runs now, so that nobody has to find it again or answer twice. */
function EarlierStart() {
  const starts = useGuidedStarts();
  const running = starts.data?.find((item) => item.autopilot_status === "ON");
  const newest = starts.data?.[0];
  const open = running ?? (newest && newest.status !== "FAILED" && !newest.autopilot_status ? newest : undefined);
  if (!open) return null;
  return (
    <div className="mb-4 max-w-xl">
      <Card title={running ? "Your autopilot is on" : "Go on where you left"}>
        <div className="flex flex-wrap items-center justify-between gap-3 text-sm">
          <p>
            {running
              ? "It runs by itself. Another guided start is only needed if you want other numbers."
              : open.status === "TESTING"
                ? "Your guided start is testing strategies now."
                : `Your guided start of ${formatDateTime(open.created_at)} is tested and ready to read.`}
          </p>
          <Link href={`/start?plan=${open.guided_start_id}`} className={buttonClass("primary")}>
            {running ? "Open the autopilot" : "Continue"}
          </Link>
        </div>
      </Card>
    </div>
  );
}

function StartForm({ home, current }: { home: Account | null; current: Account | null }) {
  const { select } = useAccount();
  const router = useRouter();
  const [amount, setAmount] = useState("10000");
  const [loss, setLoss] = useState<string>("10");
  const create = useCreateGuidedStart();
  const open = useCreateAccount();
  const { keyFor, reset } = useIdempotencyKey();
  const accountKey = useIdempotencyKey();
  const amountText = plainDecimal(amount);
  const amountOk = isPositiveDecimal(amountText);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!amountOk) return;
    if (home) {
      if (home.account_id !== current?.account_id) select(home.account_id);
      return test();
    }
    const cash = Decimal.from(amountText).compare(FIRST_CASH) > 0 ? amountText : FIRST_CASH;
    const body: Schemas["AccountCreate"] = { name: FIRST_ACCOUNT_NAME, kind: "PAPER", base_currency: "INR", starting_cash: { amount: cash, currency: "INR" } };
    open.mutate(
      { body, key: accountKey.keyFor(body) },
      {
        onSuccess(made) {
          select(made.account_id);
          test();
        },
        onError(error) {
          if (isProblem(error) && error.status < 500) accountKey.reset();
        },
      },
    );
  }

  function test() {
    const body: Schemas["GuidedStartRequest"] = { amount: { amount: amountText, currency: "INR" }, max_loss_pct: loss };
    create.mutate(
      { body, key: keyFor(body) },
      {
        onSuccess: (plan) => router.push(`/start?plan=${plan.guided_start_id}`),
        onError(error) {
          if (isProblem(error) && error.status < 500) reset();
        },
      },
    );
  }

  return (
    <form onSubmit={submit} noValidate className="max-w-xl">
      <Card title="Two questions" aside={<SimulatedBadge />}>
        <div className="space-y-5">
          <TextField
            label="Amount the bot may use (INR)"
            hint="Simulated money. The bot cannot spend more than this."
            inputMode="decimal"
            value={amount}
            error={amountOk ? undefined : "Enter a number above zero."}
            onChange={(event) => setAmount(event.target.value)}
          />
          <fieldset className="space-y-2">
            <legend className="text-sm font-medium">Loss you can accept</legend>
            {LOSSES.map((item) => (
              <label key={item.pct} className="flex min-h-11 cursor-pointer items-center gap-3 rounded-lg border border-line px-3 text-sm has-checked:border-accent">
                <input type="radio" name="loss" value={item.pct} checked={loss === item.pct} onChange={() => setLoss(item.pct)} className="size-4 accent-accent" />
                {item.label}
              </label>
            ))}
            <p className="text-xs text-fg-muted">The next page shows this as an amount in rupees before anything starts.</p>
          </fieldset>
          <ul className="list-disc space-y-1 pl-5 text-sm text-fg-muted">
            <li>The system tests a fixed list of strategies on past prices with your amount, after costs. The answer says which prices those were.</li>
            <li>It suggests one only if it passed the checks. Often none does, and then it says so.</li>
            <li>No bot or strategy can promise a profit. Nothing starts before you confirm.</li>
          </ul>
          <p className="text-sm text-fg-muted">
            {home ? (
              <>
                It runs on your paper account “{home.name}”.
              </>
            ) : (
              <>
                You have no paper account yet, so one named “{FIRST_ACCOUNT_NAME}” with simulated money is made for you.
              </>
            )}
          </p>
          <FormError error={open.error ?? create.error} />
          <Button type="submit" variant="primary" className="w-full" busy={open.isPending || create.isPending} disabled={!amountOk}>
            Test strategies for me
          </Button>
        </div>
      </Card>
    </form>
  );
}

function PlanView({ planId, account, personal }: { planId: string; account: Account; personal: boolean }) {
  const plan = useGuidedStart(planId);
  const [practice, setPractice] = useState(false);
  const [oneBot, setOneBot] = useState(false);
  if (plan.isPending) return <Loading rows={6} label="Loading the tests" />;
  if (plan.isError) return <Failure error={plan.error} onRetry={() => void plan.refetch()} what="the guided start" />;
  const data = plan.data;
  const tested = data.candidates.filter((item) => item.status === "TESTED" || item.status === "NOT_TESTED").length;
  const suggested = data.candidates.find((item) => item.candidate_id === data.suggested_candidate_id);
  const practiceCandidate = data.candidates.find((item) => item.candidate_id === data.practice_candidate_id);
  const chosen = suggested ?? (practice ? practiceCandidate : undefined);
  const done = data.status === "DONE";
  // One confirmation at a time: running by itself comes first, one bot of the person's own choice on request.
  // In an organisation a second person approves each version, so there the plan ends at that person.
  const auto = personal && (Boolean(data.autopilot) || (done && !oneBot && mayBeNamed(data).length > 0));
  return (
    <div className="grid max-w-5xl items-start gap-4 lg:grid-cols-2">
      <Card title="Your limits" aside={<SimulatedBadge />}>
        <dl className="space-y-2 text-sm">
          <Row label="Amount the bot may use">
            <MoneyText value={data.limits.capital} />
          </Row>
          <Row label="Loss you accept">
            <MoneyText value={data.limits.possible_loss} /> <span className="text-fg-muted">({formatPercent(data.request.max_loss_pct)})</span>
          </Row>
          {data.limits.in_use_pct != null && <Row label="In holdings at once, at most">{formatPercent(data.limits.in_use_pct)} of the amount</Row>}
          <Row label="Each position is sold at">{formatPercent(data.limits.stop_loss_pct)} below its cost</Row>
          <Row label="No more buying after closed losses of">
            <MoneyText value={data.limits.loss_limit} />
          </Row>
        </dl>
        <p className="mt-3 border-t border-line pt-3 text-sm text-fg-muted">{data.limits.statement}</p>
      </Card>
      <Card title="What the system decided" aside={<Badge tone={outcomeTone(data)}>{outcomeText(data)}</Badge>}>
        <div role="status" className="space-y-3 text-sm">
          {data.status === "TESTING" ? (
            <p>
              Testing {data.candidates_tried} strategies with your amount: {tested} of {data.candidates_tried} done. This usually takes a minute or two.
            </p>
          ) : (
            <p className="font-medium">{data.plain_reason}</p>
          )}
          {data.status === "DONE" && data.outcome === "NONE_SUITABLE" ? (
            <p className="text-fg-muted">Not trading is a decision too. A strategy that fails its test on past prices has given no reason to be trusted with money.</p>
          ) : null}
          <ul className="list-disc space-y-1 pl-5 text-xs text-fg-muted">
            {data.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
          <SharingNotice text={data.sharing_notice} />
          <Link href="/start" className="inline-block font-medium text-accent-text hover:underline">
            Start again with other numbers
          </Link>
          <p className="text-xs text-fg-muted">Each new start tests the same strategies again and is counted as a further attempt.</p>
        </div>
      </Card>
      <div className="lg:col-span-2">
        <Card title={`Every strategy tested (${data.candidates_tried})`} aside={<SimulatedBadge />} flush>
          <ul aria-label="Strategies tested" className="divide-y divide-line">
            {data.candidates.map((item) => (
              <CandidateRow key={item.candidate_id} item={item} suggested={item === suggested} folded={data.candidates.length > OPEN_ROWS && item !== suggested} />
            ))}
          </ul>
        </Card>
      </div>
      {auto ? (
        <div className="space-y-4 lg:col-span-2">
          <Autopilot plan={data} account={account} />
          {!data.autopilot && (suggested || practiceCandidate) ? (
            <p className="text-sm">
              <Button onClick={() => setOneBot(true)}>Set up one bot myself instead</Button>
              <span className="mt-1 block text-xs text-fg-muted">One strategy, which is not tested again each day. You decide when it stops.</span>
            </p>
          ) : null}
        </div>
      ) : null}
      {!auto && done && !suggested && practiceCandidate && !practice ? (
        <div className="lg:col-span-2">
          <Card title="Practice run">
            <div className="space-y-3 text-sm">
              <p>
                No strategy passed, so none is suggested. If you want to see how a bot works, you can run “{practiceCandidate.title}” on {practiceCandidate.symbol} as practice. It did not
                pass its test. It is the one that fell least in the test, and it runs with simulated money inside your limits.
              </p>
              <Button onClick={() => setPractice(true)}>Set up a practice run</Button>
            </div>
          </Card>
        </div>
      ) : null}
      {!auto && done && chosen ? (
        <div className="space-y-4 lg:col-span-2">
          <Confirm key={chosen.candidate_id} plan={data} candidate={chosen} account={account} personal={personal} practice={chosen !== suggested} />
        </div>
      ) : null}
    </div>
  );
}

function outcomeText(plan: Plan): string {
  if (plan.status === "TESTING") return "Testing";
  if (plan.status === "FAILED") return "Stopped";
  return plan.outcome === "SUGGESTED" ? "One strategy suggested" : "No strategy passed";
}

function outcomeTone(plan: Plan): Tone {
  if (plan.status === "TESTING") return "neutral";
  return plan.status === "DONE" && plan.outcome === "SUGGESTED" ? "accent" : "warning";
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5 border-b border-line pb-2 last:border-0 last:pb-0">
      <dt className="text-fg-muted">{label}</dt>
      <dd className="num text-right font-medium">{children}</dd>
    </div>
  );
}

function candidateBadge(item: Candidate, suggested: boolean): { text: string; tone: Tone } {
  if (item.status === "WAITING") return { text: "Waiting", tone: "neutral" };
  if (item.status === "TESTING") return { text: "Testing", tone: "neutral" };
  if (item.status === "NOT_TESTED") return { text: "Could not be tested", tone: "warning" };
  if (suggested) return { text: "Passed, suggested", tone: "accent" };
  return item.suitable ? { text: "Passed the checks", tone: "neutral" } : { text: "Did not pass", tone: "warning" };
}

/** A longer list shows each strategy as one line with its outcome; the figures open on request. */
const OPEN_ROWS = 6;

function CandidateRow({ item, suggested, folded }: { item: Candidate; suggested: boolean; folded: boolean }) {
  const badge = candidateBadge(item, suggested);
  const name = (
    <>
      {item.title} on {item.symbol} <span className="font-normal text-fg-muted">({MARKET[item.market]})</span>
      <Badge tone={badge.tone}>{badge.text}</Badge>
    </>
  );
  if (folded && (item.status === "TESTED" || item.status === "NOT_TESTED")) {
    return (
      <li className="text-sm">
        <details className="group">
          <summary className="flex min-h-11 cursor-pointer items-center gap-2 px-4 py-2 font-medium">
            <span aria-hidden="true" className="text-fg-muted transition-transform group-open:rotate-90">
              ›
            </span>
            <span className="flex min-w-0 flex-wrap items-center gap-2">{name}</span>
          </summary>
          <div className="space-y-2 px-4 pb-4">
            <CandidateDetail item={item} />
          </div>
        </details>
      </li>
    );
  }
  return (
    <li className="space-y-2 p-4 text-sm">
      <p className="flex flex-wrap items-center gap-2 font-medium">{name}</p>
      <CandidateDetail item={item} />
    </li>
  );
}

function CandidateDetail({ item }: { item: Candidate }) {
  const failed = item.checks.filter((check) => !check.passed);
  return (
    <>
      {item.status === "TESTED" ? (
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-3 lg:grid-cols-6">
          <Figure label="Result after costs">{item.result_after_costs ? <PnlText value={item.result_after_costs} /> : "None"}</Figure>
          <Figure label="Costs paid">{item.costs ? <MoneyText value={item.costs} /> : "None"}</Figure>
          <Figure label="Largest fall">
            {item.worst_fall ? <MoneyText value={item.worst_fall} /> : "None"}
            {item.worst_fall_pct ? <span className="text-fg-muted"> ({formatPercent(item.worst_fall_pct)})</span> : null}
          </Figure>
          <Figure label="Just buying and holding">{item.buy_and_hold_return_pct ? formatPercent(item.buy_and_hold_return_pct) : "None"}</Figure>
          <Figure label="Trades">{item.trades ?? 0}</Figure>
          <Figure label="Earlier tests of these rules">{item.attempts_before_this ?? 0}</Figure>
        </dl>
      ) : null}
      {failed.length > 0 ? (
        <ul className="list-disc space-y-1 pl-5 text-fg-muted">
          {failed.map((check) => (
            <li key={check.code}>{check.plain}</li>
          ))}
        </ul>
      ) : null}
      {item.status === "TESTED" && item.tested_from && item.tested_to ? (
        <p className="text-xs text-fg-muted">
          Tested on prices from {formatDay(item.tested_from.slice(0, 10))} to {formatDay(item.tested_to.slice(0, 10))}
          {item.data_source === "SYNTHETIC" ? ", which are generated and hold no real pattern" : ""}.{" "}
          {item.backtest_id ? (
            <Link href={`/strategies/backtests/${item.backtest_id}`} className="font-medium text-accent-text hover:underline">
              See the whole test
            </Link>
          ) : null}
        </p>
      ) : null}
    </>
  );
}

function Figure({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-fg-muted">{label}</dt>
      <dd className="num font-medium">{children}</dd>
    </div>
  );
}

/** The one confirmation: the rules in words, the evidence, the limits, then the person's own yes. */
function Confirm({ plan, candidate, account, personal, practice }: { plan: Plan; candidate: Candidate; account: Account; personal: boolean; practice: boolean }) {
  const router = useRouter();
  const detail = useStrategyVersion(candidate.strategy_version_id);
  const strategy = useStrategy(candidate.strategy_id);
  const limits = useStartLimits(account, plan.limits.capital);
  const { policy } = limits;
  const [agreed, setAgreed] = useState(false);
  const start = useStartGuidedBot();
  const decide = useIdempotencyKey();
  const propose = useIdempotencyKey();
  const approve = useIdempotencyKey();
  const create = useIdempotencyKey();
  const run = useIdempotencyKey();
  const limitsKey = useIdempotencyKey();
  const version = strategy.data?.versions.find((item) => item.strategy_version_id === candidate.strategy_version_id);
  const tooLarge = aboveOrderLimit([candidate], limits.limits?.max_order_notional);
  const made = start.data;
  // The person agrees to rules and evidence they can read, inside limits that are known. Until all three have loaded there is nothing to agree to.
  const needed = [
    { query: detail, what: "the rules in words" },
    { query: strategy, what: "the evidence" },
    { query: policy, what: "the risk limits" },
  ];
  // A later reload that fails keeps what was read: the form stays, with its message about steps already done.
  const failed = needed.find((item) => item.query.isError && item.query.data === undefined);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!agreed || limits.blocked || !detail.data || !version) return;
    const mandate: Schemas["MandateCreate"] = {
      account_id: account.account_id,
      strategy_version_ids: [candidate.strategy_version_id],
      instrument_ids: traded(candidate),
      mode: "PAPER",
      max_capital: plan.limits.capital,
      max_loss: plan.limits.loss_limit,
      expires_at: `${daysAhead(plan.limits.permission_days)}T23:59:59Z`,
    };
    const bot = {
      name: `${practice ? "Practice" : "Guided"}: ${candidate.title.split(":")[0]} on ${candidate.symbol}`.slice(0, 80),
      account_id: account.account_id,
      strategy_version_id: candidate.strategy_version_id,
      instrument_ids: traded(candidate),
      schedule: { kind: candidate.market === "SHARES" ? ("MARKET_HOURS" as const) : ("CONTINUOUS" as const), timezone: "Asia/Kolkata" },
      // The bot's own budget, set by the service a little below the permission so that its first full buy passes the risk check.
      parameters: { capital: plan.limits.bot_capital },
    };
    // The keys belong to this exact bot: after a lost connection the same steps are asked again and none is done twice.
    const whole = { plan: plan.guided_start_id, mandate, bot };
    start.mutate(
      {
        // Its own key: once the limits are set, the other steps must still carry the same keys.
        firstLimits: limits.first && { limits: limits.first.limits, key: limitsKey.keyFor({ account: account.account_id, limits: limits.first.limits }) },
        practice,
        version: { id: candidate.strategy_version_id, specHash: candidate.spec_hash },
        mandate,
        bot,
        keys: { decide: decide.keyFor(whole), propose: propose.keyFor(whole), approve: approve.keyFor(whole), create: create.keyFor(whole), start: run.keyFor(whole) },
      },
      {
        onSuccess: (result) => {
          if (result.notStarted === null) router.push(`/bots/${result.bot.bot_id}`);
        },
        onError(error) {
          if (isProblem(error) && error.status < 500) for (const key of [limitsKey, decide, propose, approve, create, run]) key.reset();
        },
      },
    );
  }

  if (!personal) {
    return (
      <Card title="Waiting for a second person">
        <div className="space-y-3 text-sm">
          <p>
            In a workspace with several people, a second person approves the rules and the bot’s limits: a risk officer or workspace administrator who did not write them. Nothing has been
            started. Ask one of them to review “{candidate.title}”, then create the bot from the approved version.
          </p>
          <div className="flex flex-wrap gap-2">
            <Link href={`/strategies/${candidate.strategy_id}`} className={buttonClass("secondary")}>
              Open the strategy and its approval
            </Link>
            <Link href={`/bots/new?strategy=${candidate.strategy_id}`} className={buttonClass("secondary")}>
              Create the bot once it is approved
            </Link>
          </div>
        </div>
      </Card>
    );
  }

  if (failed) {
    return (
      <Card title={practice ? "Start the practice bot" : "Start the bot"}>
        <Failure error={failed.query.error} onRetry={() => void failed.query.refetch()} what={failed.what} />
        <p className="px-4 pb-4 text-sm text-fg-muted">The bot cannot be started until this has loaded. Nothing has been started.</p>
      </Card>
    );
  }
  if (limits.pending || needed.some((item) => item.query.isPending)) return <Loading rows={5} label="Loading the rules, the evidence and the risk limits" />;
  if (!detail.data || !version) {
    return (
      <Card title={practice ? "Start the practice bot" : "Start the bot"}>
        <Failure error={null} onRetry={() => void strategy.refetch()} what="the evidence" />
        <p className="px-4 pb-4 text-sm text-fg-muted">The bot cannot be started until this has loaded. Nothing has been started.</p>
      </Card>
    );
  }

  return (
    <>
      <EvidenceCard strategyId={candidate.strategy_id} versions={[version]} />
      <form onSubmit={submit} noValidate>
        <Card title={practice ? "Start the practice bot" : "Start the bot"} aside={<SimulatedBadge />}>
          <div className="space-y-4 text-sm">
            {practice ? (
              <Notice>
                <p>This is a practice run. These rules did not pass their test, so the system does not suggest them. The bot is named “Practice” wherever it appears.</p>
              </Notice>
            ) : null}
            <section aria-label="The rules in words" className="rounded-lg border border-line p-3">
              <p className="font-medium">
                {candidate.title} on {candidate.symbol}
              </p>
              <p className="mt-1">{detail.data.summary}</p>
              <ul className="mt-2 list-disc space-y-1 pl-5 text-fg-muted">
                {candidate.risks.map((risk) => (
                  <li key={risk}>{risk}</li>
                ))}
              </ul>
            </section>
            <p>
              By confirming you approve exactly these rules as your own review, not an independent one, and allow the bot to place simulated orders by itself for{" "}
              {plan.limits.permission_days} days: at most <MoneyText value={plan.limits.capital} /> in use, and no more buying once closed trades have lost{" "}
              <MoneyText value={plan.limits.loss_limit} />. Every order still passes the risk check. You can pause or stop the bot, withdraw this, or use the emergency stop at any time.
            </p>
            <StartLimitsNote start={limits} />
            {tooLarge ? <OrderLimitNotice order={tooLarge} limit={limits.limits!.max_order_notional} /> : null}
            <CheckboxField
              label={practice ? "I understand this is practice with rules that did not pass, and allow the bot to trade simulated money inside these limits" : "I have read the rules and the evidence, and allow the bot to trade simulated money inside these limits"}
              hint="It does not ask before each order. It can lose money, up to and beyond the loss you accept if a price jumps."
              checked={agreed}
              onChange={(event) => setAgreed(event.target.checked)}
            />
            <FormError error={start.error} />
            {start.isError ? <p className="text-fg-muted">Steps already done are kept. Press the button again to carry on from where it stopped.</p> : null}
            {made && made.notStarted !== null ? (
              <Notice>
                <p>The bot was created with its limits, but it could not be started.</p>
                <FormError error={made.notStarted} />
                <Link href={`/bots/${made.bot.bot_id}`} className="font-medium text-accent-text hover:underline">
                  Open the bot
                </Link>
              </Notice>
            ) : (
              <Button type="submit" variant="primary" className="w-full" busy={start.isPending} disabled={!agreed || limits.blocked}>
                {practice ? "Start the practice bot" : "Start the bot"}
              </Button>
            )}
          </div>
        </Card>
      </form>
    </>
  );
}
