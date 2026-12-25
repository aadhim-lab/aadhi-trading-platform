"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import type { Route } from "next";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Dialog } from "@/components/ui/dialog";
import { SelectField, TextField } from "@/components/ui/field";
import { MoneyText } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { DATA_SOURCE, EVALUATION_BASELINE, EVALUATION_METRIC, EVALUATION_STATUS, copy, humanize } from "@/lib/copy";
import { formatDateTime, formatPercent, formatQuantity } from "@/lib/format";
import { useBacktests, useCreateEvaluation, useEvaluation, useEvaluations, useStrategy } from "@/lib/queries";
import { Fact, MEASURES, MadeUpPrices } from "./backtest";
import { InstrumentName } from "./instrument-name";
import { dayStart, daysAgo } from "./strategies";

type Strategy = Schemas["Strategy"];
type Evaluation = Schemas["ExperimentResult"];
type Protocol = Schemas["ExperimentProtocol"];

const DAY_MS = 86_400_000;
const SHORTEST = 30;
/** Meeting the plan is not a pass, so it is not shown in green before somebody confirmed it. */
const TONE: Partial<Record<Evaluation["status"], Tone>> = { AWAITING_SIGN_OFF: "warning", PASSED: "positive", FAILED: "negative" };

const statusText = (check: Evaluation) => (check.reasons?.includes("COULD_NOT_RUN") ? "Could not run" : EVALUATION_STATUS[check.status]);
const day = (iso: string) => iso.slice(0, 10);
const versionName = (strategy: Strategy | undefined, id: string) => {
  const found = strategy?.versions.find((item) => item.strategy_version_id === id);
  return found ? `Version ${found.version}` : "Not known";
};

function figure(metric: string, value: string | null | undefined): string {
  if (!value) return "Not known";
  return metric === "NET_RETURN" ? formatPercent(value) : formatQuantity(value);
}

const columns = (strategy: Strategy): ReadonlyArray<Column<Evaluation>> => [
  {
    key: "period",
    header: "Unseen prices",
    primary: true,
    cell: (check) => (
      <Link href={`/strategies/evaluations/${check.evaluation_id}` as Route} className="num font-semibold text-accent-text hover:underline">
        {day(check.protocol.holdout_from)} to {day(check.protocol.holdout_to)}
      </Link>
    ),
  },
  { key: "rules", header: "Rules", cell: (check) => versionName(strategy, check.protocol.strategy_version_id) },
  { key: "result", header: "Result", cell: (check) => <Badge tone={TONE[check.status] ?? "neutral"}>{statusText(check)}</Badge> },
];

export function EvaluationsCard({ strategy, mayPlan }: { strategy: Strategy; mayPlan: boolean }) {
  const checks = useEvaluations(strategy.strategy_id);
  const [planning, setPlanning] = useState(false);
  const rows = checks.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Card
      title="Final checks on unseen prices"
      flush
      aside={
        <>
          <SimulatedBadge />
          {mayPlan && strategy.versions.length > 0 ? (
            <Button size="sm" onClick={() => setPlanning(true)}>
              Plan one
            </Button>
          ) : null}
        </>
      }
    >
      {checks.isPending ? (
        <Loading label="Loading final checks" />
      ) : checks.isError ? (
        <Failure error={checks.error} onRetry={() => void checks.refetch()} what="final checks" />
      ) : rows.length === 0 ? (
        <Empty title="No final check yet">
          A test can be repeated until it looks good. A final check cannot: its plan is fixed first, and it runs once on prices no test has read.
        </Empty>
      ) : (
        <>
          <SharingNotice text={rows.find((row) => row.sharing_notice)?.sharing_notice} className="px-4 pb-3" />
          <DataList caption="Final checks on unseen prices" columns={columns(strategy)} rows={rows} rowKey={(row) => row.evaluation_id} />
        </>
      )}
      {checks.hasNextPage ? (
        <div className="flex justify-center border-t border-line p-3">
          <Button size="sm" busy={checks.isFetchingNextPage} onClick={() => void checks.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
      <Dialog open={planning} onClose={() => setPlanning(false)} title="Plan a final check">
        <PlanForm strategy={strategy} onDone={() => setPlanning(false)} />
      </Dialog>
    </Card>
  );
}

/** The first day from which no test shown here has read a price, or "" when nothing was read. */
export function firstUnseenDay(tests: readonly Schemas["Backtest"][]): string {
  const last = Math.max(0, ...tests.map((test) => (test.effective_to ? Date.parse(test.effective_to) : 0)));
  return last === 0 ? "" : new Date(Math.ceil(last / DAY_MS) * DAY_MS).toISOString().slice(0, 10);
}

function PlanForm({ strategy, onDone }: { strategy: Strategy; onDone: () => void }) {
  const tests = useBacktests(strategy.strategy_id);
  if (tests.isPending) return <Loading label="Loading earlier tests" />;
  if (tests.isError) return <Failure error={tests.error} onRetry={() => void tests.refetch()} what="earlier tests" />;
  const all = tests.data.pages.flatMap((page) => page.items);
  return <PlanFields strategy={strategy} tests={all} onDone={onDone} />;
}

function PlanFields({ strategy, tests, onDone }: { strategy: Strategy; tests: readonly Schemas["Backtest"][]; onDone: () => void }) {
  const router = useRouter();
  const create = useCreateEvaluation();
  const { keyFor } = useIdempotencyKey();
  const tested = strategy.versions.filter((version) =>
    tests.some((test) => test.status === "SUCCEEDED" && test.request.strategy_version_id === version.strategy_version_id),
  );
  const unseen = firstUnseenDay(tests);
  const [version, setVersion] = useState(tested.at(-1)?.strategy_version_id ?? "");
  const [from, setFrom] = useState(unseen);
  const [to, setTo] = useState(() => daysAgo(0));
  const [baseline, setBaseline] = useState<Protocol["baseline"]>("BUY_AND_HOLD");
  const [metric, setMetric] = useState("NET_RETURN");
  const [least, setLeast] = useState(String(SHORTEST));

  if (tested.length === 0) {
    return <p className="text-sm">Test this strategy on past prices first. A final check uses the instruments, starting money and costs of the newest test.</p>;
  }
  const leastDays = /^\d{1,5}$/.test(least) ? Number.parseInt(least, 10) : 0;
  const length = from && to ? (Date.parse(dayStart(to)) - Date.parse(dayStart(from))) / DAY_MS : 0;
  const leastOk = leastDays >= SHORTEST;
  const fromError = from !== "" && from < unseen ? `A test already read prices up to ${unseen}.` : undefined;
  const toError = to > daysAgo(0) ? "Cannot be in the future." : length < Math.max(leastDays, SHORTEST) ? "The period is shorter than the least number of days." : undefined;
  const ready = version !== "" && from !== "" && to !== "" && leastOk && !fromError && !toError;

  function start(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    const body: Protocol = {
      strategy_version_id: version,
      baseline,
      primary_metric: metric,
      holdout_from: dayStart(from),
      holdout_to: dayStart(to),
      min_days: leastDays,
    };
    create.mutate(
      { body, key: keyFor(body) },
      { onSuccess: (check) => router.push(`/strategies/evaluations/${check.evaluation_id}` as Route) },
    );
  }

  return (
    <form onSubmit={start} noValidate className="space-y-4">
      <p className="text-sm">
        This runs once. The plan cannot be changed afterwards, and no later test of this strategy can read prices from the first day on. The
        result is kept whatever it says.
      </p>
      {unseen > daysAgo(SHORTEST) ? (
        <p role="note" className="rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">
          Earlier tests read prices up to {unseen}, so fewer than {SHORTEST} unseen days are left. Come back later, or hold back prices when you
          first test your next strategy.
        </p>
      ) : null}
      <SelectField label="Rules to check" value={version} onChange={(event) => setVersion(event.target.value)}>
        {tested.map((item) => (
          <option key={item.strategy_version_id} value={item.strategy_version_id}>
            Version {item.version}
          </option>
        ))}
      </SelectField>
      <div className="grid grid-cols-2 gap-3">
        <TextField label="From" type="date" value={from} error={fromError} onChange={(event) => setFrom(event.target.value)} />
        <TextField label="To" type="date" value={to} error={toError} onChange={(event) => setTo(event.target.value)} />
      </div>
      <TextField
        label="Least number of days with prices"
        inputMode="numeric"
        value={least}
        error={leastOk ? undefined : `Enter a whole number of ${SHORTEST} or more.`}
        hint="Choose a period somewhat longer than this. Days when the market is closed at either end do not count."
        onChange={(event) => setLeast(event.target.value.trim())}
      />
      <SelectField label="What it must beat" value={baseline} onChange={(event) => setBaseline(event.target.value as Protocol["baseline"])}>
        {(Object.keys(EVALUATION_BASELINE) as Protocol["baseline"][]).map((item) => (
          <option key={item} value={item}>
            {EVALUATION_BASELINE[item]}
          </option>
        ))}
      </SelectField>
      <SelectField label="The figure that decides" value={metric} onChange={(event) => setMetric(event.target.value)}>
        {Object.entries(EVALUATION_METRIC).map(([item, label]) => (
          <option key={item} value={item}>
            {label}
          </option>
        ))}
      </SelectField>
      <FormError error={create.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Cancel</Button>
        <Button type="submit" variant="primary" busy={create.isPending} disabled={!ready}>
          Lock the plan and run it
        </Button>
      </div>
    </form>
  );
}

export function EvaluationScreen({ evaluationId }: { evaluationId: string }) {
  const query = useEvaluation(evaluationId);
  const strategy = useStrategy(query.data?.strategy_id ?? "");
  const check = query.data;
  const running = check?.status === "REGISTERED" || check?.status === "RUNNING";
  return (
    <>
      <Link
        href={check?.strategy_id ? `/strategies/${check.strategy_id}` : "/strategies"}
        className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0"
      >
        <ArrowLeft aria-hidden="true" className="size-4" />
        {strategy.data?.name ?? copy.strategies}
      </Link>
      {query.isPending ? (
        <Loading rows={6} label="Loading the final check" />
      ) : query.isError ? (
        <Failure error={query.error} onRetry={() => void query.refetch()} what="this final check" />
      ) : check ? (
        <>
          <PageHeader title="Final check">
            <Badge tone={TONE[check.status] ?? "neutral"}>{statusText(check)}</Badge>
            {check.simulated ? <SimulatedBadge /> : null}
            {check.instrument_ids?.map((id) => <InstrumentName key={id} id={id} />)}
          </PageHeader>
          <div className="space-y-4">
            <SharingNotice text={check.sharing_notice} />
            {running ? (
              <Card>
                <Loading rows={3} label="The check is running" />
                <p role="status" className="px-4 pb-2 text-sm text-fg-muted">
                  It runs once and continues on the server if you leave this page.
                </p>
              </Card>
            ) : (
              <Outcome check={check} />
            )}
            <Plan check={check} strategy={strategy.data} />
          </div>
        </>
      ) : null}
    </>
  );
}

function Outcome({ check }: { check: Evaluation }) {
  const { metrics, protocol } = check;
  const earlier = check.earlier_evaluations ?? 0;
  return (
    <>
      <Card title="What it showed">
        <p className="text-sm">{check.plain_reason ?? "No reason was given."}</p>
        {metrics ? (
          <dl className="mt-3 grid gap-x-8 gap-y-2 text-sm md:grid-cols-2">
            <Fact label={EVALUATION_METRIC[protocol.primary_metric] ?? humanize(protocol.primary_metric)}>
              {figure(protocol.primary_metric, check.primary_value)}
            </Fact>
            <Fact label={EVALUATION_BASELINE[protocol.baseline]}>{figure(protocol.primary_metric, check.baseline_value)}</Fact>
          </dl>
        ) : null}
        {check.status === "AWAITING_SIGN_OFF" ? (
          <p className="mt-3 text-sm text-fg-muted">Confirming by a second person is not part of the beta yet.</p>
        ) : null}
        {earlier > 0 ? (
          <p className="mt-3 text-sm text-warning">
            {earlier} {earlier === 1 ? "final check was" : "final checks were"} registered for this strategy before. The more are tried, the more
            likely one succeeds by luck.
          </p>
        ) : null}
        {check.data_source === "SYNTHETIC" ? <MadeUpPrices /> : null}
      </Card>
      {metrics ? (
        <Card title="Results on unseen prices">
          <dl className="grid gap-x-8 gap-y-2 text-sm md:grid-cols-2">
            {MEASURES.map(({ label, cell }) => (
              <Fact key={label} label={label}>
                {cell(metrics)}
              </Fact>
            ))}
          </dl>
        </Card>
      ) : null}
    </>
  );
}

function Plan({ check, strategy }: { check: Evaluation; strategy: Strategy | undefined }) {
  const { protocol } = check;
  return (
    <Card title="The plan, fixed before the run">
      <dl className="grid gap-x-8 gap-y-2 text-sm md:grid-cols-2">
        <Fact label="Unseen prices">
          {day(protocol.holdout_from)} to {day(protocol.holdout_to)}
        </Fact>
        <Fact label="Rules checked">{versionName(strategy, protocol.strategy_version_id)}</Fact>
        <Fact label="Must beat">{EVALUATION_BASELINE[protocol.baseline]}</Fact>
        <Fact label="Decided by">{EVALUATION_METRIC[protocol.primary_metric] ?? humanize(protocol.primary_metric)}</Fact>
        <Fact label="Least days">{protocol.min_days}</Fact>
        {check.days_tested != null ? <Fact label="Days found">{check.days_tested}</Fact> : null}
        {check.initial_capital ? (
          <Fact label="Starting money">
            <MoneyText value={check.initial_capital} />
          </Fact>
        ) : null}
        {check.cost_model_version ? <Fact label="Costs assumed">{check.cost_model_version}</Fact> : null}
        {check.data_source ? <Fact label="Prices">{DATA_SOURCE[check.data_source]}</Fact> : null}
        {check.registered_at ? <Fact label="Fixed on">{formatDateTime(check.registered_at)}</Fact> : null}
      </dl>
      {check.settings_from_backtest_id ? (
        <p className="mt-3 text-sm">
          <Link href={`/strategies/backtests/${check.settings_from_backtest_id}`} className="text-accent-text hover:underline">
            See the test its settings come from
          </Link>
        </p>
      ) : null}
      <p className="mt-3 text-xs text-fg-muted">
        Fingerprint of the plan <span className="num break-all">{check.protocol_hash}</span>
      </p>
    </Card>
  );
}
