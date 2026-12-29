"use client";

import type { Schemas } from "@aadhi/contracts";
import type { Route } from "next";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField } from "@/components/ui/field";
import { PnlText } from "@/components/ui/money";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Failure, Loading } from "@/components/ui/states";
import { DATA_SOURCE, EVALUATION_BASELINE, EVALUATION_STATUS, VERDICT } from "@/lib/copy";
import { formatMoney, formatPercent, shorten } from "@/lib/format";
import { useBacktests, useCostModels, useEvaluations } from "@/lib/queries";
import { readPath, type Spec } from "@/lib/spec";
import { Fact, MadeUpPrices, percent } from "./backtest";
import { InstrumentName } from "./instrument-name";
import { VERDICT_TONE } from "./strategies";

type Backtest = Schemas["Backtest"];
type Evaluation = Schemas["ExperimentResult"];
type Metrics = Schemas["BacktestMetrics"];
type Version = Schemas["StrategyVersion"];

/** What one test or final check says, in one shape. */
interface Evidence {
  kind: "CHECK" | "TEST";
  href: Route;
  badge: { text: string; tone: Tone };
  reason: string | null | undefined;
  metrics: Metrics;
  unseen: boolean;
  from: string;
  to: string;
  instrumentIds: readonly string[];
  source: Schemas["DataSource"] | null | undefined;
  dataset: string | null | undefined;
  engine: string | undefined;
  costs: string | undefined;
  before: number;
  notice: string | null | undefined;
  baseline?: Schemas["ExperimentProtocol"]["baseline"];
}

const CHECK_TONE: Partial<Record<Evaluation["status"], Tone>> = { AWAITING_SIGN_OFF: "warning", PASSED: "positive", FAILED: "negative" };

function fromCheck(check: Evaluation, metrics: Metrics): Evidence {
  return {
    kind: "CHECK",
    href: `/strategies/evaluations/${check.evaluation_id}` as Route,
    badge: { text: EVALUATION_STATUS[check.status], tone: CHECK_TONE[check.status] ?? "neutral" },
    reason: check.plain_reason,
    metrics,
    unseen: true,
    from: metrics.from ?? check.protocol.holdout_from,
    to: metrics.to ?? check.protocol.holdout_to,
    instrumentIds: check.instrument_ids ?? [],
    source: check.data_source,
    dataset: check.dataset_hash,
    engine: check.engine_version,
    costs: check.cost_model_version,
    before: check.earlier_evaluations ?? 0,
    notice: check.sharing_notice,
    baseline: check.protocol.baseline,
  };
}

function fromTest(test: Backtest, metrics: Metrics): Evidence {
  const verdict = test.assessment?.verdict;
  return {
    kind: "TEST",
    href: `/strategies/backtests/${test.backtest_id}` as Route,
    badge: verdict ? { text: VERDICT[verdict], tone: VERDICT_TONE[verdict] } : { text: "Not judged", tone: "neutral" },
    reason: test.assessment?.plain_reason,
    metrics,
    unseen: Boolean(test.out_of_sample),
    from: metrics.from ?? test.request.from,
    to: metrics.to ?? test.effective_to ?? test.request.to,
    instrumentIds: test.request.instrument_ids,
    source: test.data_source,
    dataset: test.dataset_hash,
    engine: test.engine_version,
    costs: test.request.cost_model_version,
    before: test.attempts_before_this ?? 0,
    notice: test.sharing_notice,
  };
}

/**
 * The one result that speaks for a version. A final check comes first, then a test judged on
 * prices it had not seen, then any other test. Of each kind the newest, never the best looking.
 * Both lists are newest first.
 */
export function evidenceFor(versionId: string, checks: readonly Evaluation[], tests: readonly Backtest[]): Evidence | null {
  for (const check of checks) {
    if (check.protocol.strategy_version_id === versionId && check.metrics) return fromCheck(check, check.metrics);
  }
  const done = tests.filter((test) => test.request.strategy_version_id === versionId && test.status === "SUCCEEDED");
  const test = done.find((item) => item.out_of_sample) ?? done[0];
  const metrics = test?.out_of_sample ?? test?.in_sample;
  return test && metrics ? fromTest(test, metrics) : null;
}

/** What a strategy version was tested on, against what, at which risk, and what that leaves open. */
export function EvidenceCard({ strategyId, versions }: { strategyId: string; versions: readonly Version[] }) {
  const [chosen, setChosen] = useState<string | null>(null);
  const version = versions.find((item) => item.strategy_version_id === chosen) ?? versions[versions.length - 1];
  const tests = useBacktests(strategyId);
  const checks = useEvaluations(strategyId);
  if (!version) return null;
  const failed = tests.isError ? tests : checks.isError ? checks : null;
  const evidence =
    tests.data && checks.data
      ? evidenceFor(
          version.strategy_version_id,
          checks.data.pages.flatMap((page) => page.items),
          tests.data.pages.flatMap((page) => page.items),
        )
      : null;
  const more = tests.hasNextPage || checks.hasNextPage;
  return (
    <Card
      title="Evidence Card"
      aside={
        <>
          {evidence ? <Badge tone={evidence.badge.tone}>{evidence.badge.text}</Badge> : null}
          <SimulatedBadge />
        </>
      }
    >
      <div className="space-y-4">
        {versions.length > 1 ? (
          <div className="max-w-xs">
            <SelectField label="Evidence for" value={version.strategy_version_id} onChange={(event) => setChosen(event.target.value)}>
              {versions.toReversed().map((item) => (
                <option key={item.strategy_version_id} value={item.strategy_version_id}>
                  Version {item.version}
                </option>
              ))}
            </SelectField>
          </div>
        ) : null}
        {failed ? (
          <Failure error={failed.error} onRetry={() => void failed.refetch()} what="the evidence" />
        ) : tests.isPending || checks.isPending ? (
          <Loading rows={4} label="Loading the evidence" />
        ) : evidence ? (
          <Body evidence={evidence} version={version} />
        ) : (
          <div className="space-y-3 text-sm">
            <p>
              {more ? `The newest tests hold no finished result for version ${version.version}.` : `Version ${version.version} has no finished test, so nothing supports it yet.`}{" "}
              Results of another version do not count for it.
            </p>
            {more ? (
              <Button
                size="sm"
                busy={tests.isFetchingNextPage || checks.isFetchingNextPage}
                onClick={() => {
                  if (tests.hasNextPage) void tests.fetchNextPage();
                  if (checks.hasNextPage) void checks.fetchNextPage();
                }}
              >
                Look further back
              </Button>
            ) : null}
            <RuleLimits spec={version.spec as Spec} />
          </div>
        )}
      </div>
    </Card>
  );
}

const day = (iso: string) => iso.slice(0, 10);

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title}>
      <h3 className="mb-2 text-sm font-semibold">{title}</h3>
      {children}
    </section>
  );
}

function Hash({ value }: { value: string | null | undefined }) {
  return value ? <span title={value}>{shorten(value)}</span> : "Not recorded";
}

function Body({ evidence, version }: { evidence: Evidence; version: Version }) {
  const { metrics } = evidence;
  const models = useCostModels();
  return (
    <>
      <SharingNotice text={evidence.notice} />
      <div className="space-y-1 text-sm">
        {evidence.reason ? <p>{evidence.reason}</p> : null}
        <p className="text-fg-muted">
          From the newest {evidence.kind === "CHECK" ? "final check" : "test"} of version {version.version}, whether it went well or not.{" "}
          <Link href={evidence.href} className="font-medium text-accent-text hover:underline">
            See all its results
          </Link>
        </p>
      </div>
      <div className="grid gap-x-8 gap-y-5 md:grid-cols-2">
        <Section title="Test data">
          <dl className="space-y-2 text-sm">
            <Fact label="Instruments">
              {evidence.instrumentIds.length > 0 ? evidence.instrumentIds.map((id) => <span key={id} className="block"><InstrumentName id={id} /></span>) : "Not recorded"}
            </Fact>
            <Fact label="Period">
              {day(evidence.from)} to {day(evidence.to)}
            </Fact>
            <Fact label="Prices">{evidence.source ? DATA_SOURCE[evidence.source] : "Not recorded"}</Fact>
            <Fact label="Seen while tuning">{evidence.unseen ? "No" : "Possibly"}</Fact>
            <Fact label="Data version">
              <Hash value={evidence.dataset} />
            </Fact>
            <Fact label="Rules version">
              <Hash value={version.spec_hash} />
            </Fact>
            <Fact label="Test engine">{evidence.engine ?? "Not recorded"}</Fact>
          </dl>
        </Section>
        <Section title="Against doing something simpler">
          <dl className="space-y-2 text-sm">
            <Fact label="This strategy, after costs">{percent(metrics.return_pct)}</Fact>
            <Fact label="Likely range (90%)">
              {metrics.return_low_pct && metrics.return_high_pct ? `${formatPercent(metrics.return_low_pct)} to ${formatPercent(metrics.return_high_pct)}` : "Not known"}
            </Fact>
            <Fact label="Buying and holding">{percent(metrics.benchmark_return_pct)}</Fact>
            <Fact label="Keeping cash">{percent(metrics.cash_return_pct)}</Fact>
            {evidence.baseline ? <Fact label="It had to beat">{EVALUATION_BASELINE[evidence.baseline]}</Fact> : null}
            <Fact label="Costs assumed">{models.data?.find((item) => item.version === evidence.costs)?.title ?? evidence.costs ?? "Not recorded"}</Fact>
          </dl>
        </Section>
        <Section title="Risk">
          <dl className="space-y-2 text-sm">
            <Fact label="Largest fall from a peak">{percent(metrics.max_drawdown_pct)}</Fact>
            <Fact label="Same, buying and holding">{percent(metrics.benchmark_max_drawdown_pct)}</Fact>
            <Fact label="Yearly swings">{percent(metrics.volatility_pct)}</Fact>
            <Fact label="If costs were doubled">{metrics.stressed_net_pnl ? <PnlText value={metrics.stressed_net_pnl} /> : "Not known"}</Fact>
            <Fact label="Time with money at risk">{percent(metrics.exposure_pct)}</Fact>
          </dl>
        </Section>
        <Section title="Limits">
          <RuleLimits spec={version.spec as Spec} />
          <ul aria-label="What this does not show" className="mt-3 list-disc space-y-1 pl-5 text-sm">
            <li>
              It rests on {metrics.trades} {metrics.trades === 1 ? "trade" : "trades"}. Fewer trades prove less.
            </li>
            {evidence.unseen ? null : <li>It was judged on prices it may have been tuned to, which proves little.</li>}
            {evidence.before > 0 ? (
              <li>
                {evidence.before} earlier {evidence.kind === "CHECK" ? (evidence.before === 1 ? "final check" : "final checks") : evidence.before === 1 ? "test" : "tests"} of this
                strategy. The more that are tried, the more likely one looks good by luck.
              </li>
            ) : null}
            {metrics.capacity_estimate ? <li>Beyond about {formatMoney(metrics.capacity_estimate)} its orders would be too large for the volume in the test.</li> : null}
            {metrics.unpaid_purchases ? (
              <li>
                {metrics.unpaid_purchases} {metrics.unpaid_purchases === 1 ? "time" : "times"} the rules wanted to buy and the money left did not pay for one lot. Those
                purchases are missing here, so this result says little about the rules.
              </li>
            ) : null}
            <li>Past results do not tell what comes next.</li>
          </ul>
        </Section>
      </div>
      {evidence.source === "SYNTHETIC" ? <MadeUpPrices /> : null}
    </>
  );
}

const RULE_LIMITS = [
  ["risk.stop_loss_pct", "Sells after a fall of"],
  ["risk.trailing_stop_pct", "Sells after a fall from the top of"],
  ["risk.breakeven_after_pct", "Moves the stop up to the cost after a rise of"],
  ["risk.first_target.rise_pct", "Sells a part once after a rise of"],
  ["risk.first_target.sell_pct", "The part sold then"],
  ["risk.take_profit_pct", "Sells after a rise of"],
] as const;

/** The protective exits written in the rules. Their absence is said, not left out. */
function RuleLimits({ spec }: { spec: Spec }) {
  const set = RULE_LIMITS.flatMap(([path, label]) => {
    const value = readPath(spec, path);
    return typeof value === "string" || typeof value === "number" ? [{ path, label, value: String(value) }] : [];
  });
  // A stop that only moves after a rise protects nothing before it, so it does not count here.
  const stops = set.some((item) => item.path === "risk.stop_loss_pct" || item.path === "risk.trailing_stop_pct");
  return (
    <div className="space-y-2 text-sm">
      {set.length > 0 ? (
        <dl className="space-y-2">
          {set.map((item) => (
            <Fact key={item.label} label={item.label}>
              {formatPercent(item.value)}
            </Fact>
          ))}
        </dl>
      ) : null}
      {stops ? null : <p>The rules have no stop loss, so a position can keep falling until the rules sell it.</p>}
    </div>
  );
}
