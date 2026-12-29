"use client";

import type { Schemas } from "@aadhi/contracts";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Dialog } from "@/components/ui/dialog";
import { SelectField, TextField } from "@/components/ui/field";
import { PnlText } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { BACKTEST_STATUS, STRATEGY_KIND, STRATEGY_STATUS, VERDICT, copy, humanize } from "@/lib/copy";
import { formatDateTime, isPositiveDecimal, plainDecimal } from "@/lib/format";
import {
  useBacktests,
  useCostModels,
  useCreateBacktest,
  useCreateStrategyVersion,
  useInstrument,
  useMe,
  useStrategies,
  useStrategy,
  useStrategyTemplates,
  useSuspendStrategy,
} from "@/lib/queries";
import { canBuildStrategies, canSetLimits, canTrade } from "@/lib/roles";
import { readGoal } from "@/lib/goal";
import { readWeights, readableSummary, type Spec } from "@/lib/spec";
import { EvaluationsCard } from "./evaluations";
import { EvidenceCard } from "./evidence-card";
import { InstrumentName } from "./instrument-name";
import { InstrumentPicker } from "./order-ticket";
import { BackToStrategies, SpecForm } from "./strategy-builder";
import { VersionCode } from "./strategy-code";
import { useGoalMarket } from "./strategy-goal";
import { ApprovalCard, versionInForce } from "./version-approval";

type Strategy = Schemas["Strategy"];
type Backtest = Schemas["Backtest"];

const STATUS_TONE: Partial<Record<Strategy["status"], Tone>> = { VALIDATED: "positive", SUSPENDED: "negative" };
export const VERDICT_TONE: Record<Schemas["BacktestVerdict"], Tone> = {
  PASSES_RESEARCH_GATE: "positive",
  NOT_ENOUGH_EVIDENCE: "warning",
  NOT_PROFITABLE_AFTER_COSTS: "negative",
  BASELINE_STRONGER: "negative",
  COST_FRAGILE: "negative",
  LIKELY_OVERFIT: "negative",
};

/** The number of the version a test ran on: its result belongs to those rules and no others. */
export function versionOf(strategy: Strategy | undefined, test: Backtest): number | null {
  return strategy?.versions.find((item) => item.strategy_version_id === test.request.strategy_version_id)?.version ?? null;
}

const kindOf = (kind: Schemas["StrategyKind"]) => STRATEGY_KIND[kind] ?? humanize(kind);

const STRATEGY_COLUMNS: ReadonlyArray<Column<Strategy>> = [
  {
    key: "name",
    header: "Strategy",
    primary: true,
    cell: (strategy) => (
      <Link href={`/strategies/${strategy.strategy_id}`} className="font-semibold text-accent-text hover:underline">
        {strategy.name}
      </Link>
    ),
  },
  { key: "kind", header: "Type", cell: (strategy) => kindOf(strategy.kind) },
  {
    key: "status",
    header: "Status",
    cell: (strategy) => <Badge tone={STATUS_TONE[strategy.status] ?? "neutral"}>{STRATEGY_STATUS[strategy.status]}</Badge>,
  },
  { key: "versions", header: "Versions", numeric: true, cell: (strategy) => strategy.versions.length },
  { key: "created", header: "Created", cell: (strategy) => <span className="num">{formatDateTime(strategy.created_at)}</span> },
];

export function StrategiesScreen() {
  const strategies = useStrategies();
  const me = useMe();
  const rows = strategies.data?.pages.flatMap((page) => page.items) ?? [];
  const mayBuild = me.data ? canBuildStrategies(me.data.membership.roles) : false;
  const start = mayBuild ? (
    <Link href="/strategies/new" className={buttonClass("primary")}>
      New strategy
    </Link>
  ) : null;
  return (
    <>
      <PageHeader title={copy.strategies}>
        <span>Write trading rules and test them on past prices before they go anywhere near an account.</span>
        {rows.length > 0 ? start : null}
        <Link href="/strategies/opportunities" className={buttonClass("secondary")}>
          {copy.opportunities}
        </Link>
        <Link href="/strategies/sources" className={buttonClass("secondary")}>
          {copy.signalSources}
        </Link>
      </PageHeader>
      <Card flush>
        {strategies.isPending ? (
          <Loading label="Loading strategies" />
        ) : strategies.isError ? (
          <Failure error={strategies.error} onRetry={() => void strategies.refetch()} what="strategies" />
        ) : rows.length === 0 ? (
          <Empty title="No strategies yet" action={start}>
            Start from a template. Each one says when it makes sense and when it loses money.
          </Empty>
        ) : (
          <DataList caption="Strategies" columns={STRATEGY_COLUMNS} rows={rows} rowKey={(row) => row.strategy_id} />
        )}
      </Card>
      {strategies.hasNextPage ? (
        <div className="mt-4 flex justify-center">
          <Button busy={strategies.isFetchingNextPage} onClick={() => void strategies.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
    </>
  );
}

export function StrategyScreen({ strategyId }: { strategyId: string }) {
  const strategy = useStrategy(strategyId);
  const me = useMe();
  const [open, setOpen] = useState<"change" | "suspend" | null>(null);
  if (strategy.isPending) {
    return (
      <>
        <BackToStrategies />
        <Loading rows={6} label="Loading the strategy" />
      </>
    );
  }
  if (strategy.isError) {
    return (
      <>
        <BackToStrategies />
        <Failure error={strategy.error} onRetry={() => void strategy.refetch()} what="this strategy" />
      </>
    );
  }
  const data = strategy.data;
  const roles = me.data?.membership.roles ?? [];
  const mayBuild = canBuildStrategies(roles);
  const maySuspend = data.status !== "SUSPENDED" && (canSetLimits(roles) || me.data?.user.user_id === data.created_by);
  const latest = data.versions[data.versions.length - 1];
  return (
    <>
      <BackToStrategies />
      <PageHeader title={data.name}>
        <Badge>{kindOf(data.kind)}</Badge>
        <Badge tone={STATUS_TONE[data.status] ?? "neutral"}>{STRATEGY_STATUS[data.status]}</Badge>
        {versionInForce(data) && canTrade(roles) && data.status !== "SUSPENDED" && data.status !== "RETIRED" ? (
          <Link href={`/bots/new?strategy=${data.strategy_id}`} className={buttonClass("secondary", "sm")}>
            Run as a bot
          </Link>
        ) : null}
      </PageHeader>
      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_24rem]">
        <div className="space-y-4">
          <Card
            title="The rules"
            aside={
              <>
                {data.versions.length > 1 ? (
                  <Link href={`/strategies/${data.strategy_id}/compare`} className={buttonClass("secondary", "sm")}>
                    Compare versions
                  </Link>
                ) : null}
                {mayBuild ? (
                  <Button size="sm" onClick={() => setOpen("change")}>
                    Change
                  </Button>
                ) : null}
                {maySuspend ? (
                  <Button size="sm" onClick={() => setOpen("suspend")}>
                    Suspend
                  </Button>
                ) : null}
              </>
            }
          >
            <p className="text-sm">{data.summary ? readableSummary(data.summary) : "No summary was given."}</p>
            <p className="mt-3 text-xs text-fg-muted">
              {latest ? `Version ${latest.version}, saved ` : "No version saved yet."}
              {latest ? <span className="num">{formatDateTime(latest.created_at)}</span> : null}
              {latest ? ". A version never changes; new rules make a new version." : null}
            </p>
            {latest ? (
              <div className="mt-3">
                <VersionCode key={latest.strategy_version_id} versionId={latest.strategy_version_id} />
              </div>
            ) : null}
            {data.holdout_from ? (
              <p className="mt-2 text-xs text-fg-muted">
                Prices from <span className="num">{formatDateTime(data.holdout_from)}</span> on are held back. No test of this strategy reads them.
              </p>
            ) : null}
          </Card>
          <EvidenceCard strategyId={data.strategy_id} versions={data.versions} />
          {latest ? <ApprovalCard strategy={data} /> : null}
          <BacktestsCard strategy={data} />
          <EvaluationsCard strategy={data} mayPlan={mayBuild} />
        </div>
        {mayBuild ? (
          <Card title="Test on past prices">
            {latest ? (
              <BacktestForm key={latest.strategy_version_id} version={latest} heldOut={Boolean(data.holdout_from)} />
            ) : (
              <SaveVersion strategy={data} />
            )}
          </Card>
        ) : null}
      </div>
      <Dialog open={open === "change"} onClose={() => setOpen(null)} title="Change the rules">
        <ChangeRules strategy={data} onDone={() => setOpen(null)} />
      </Dialog>
      <Dialog open={open === "suspend"} onClose={() => setOpen(null)} title="Suspend this strategy" tone="danger">
        <Suspend strategy={data} onDone={() => setOpen(null)} />
      </Dialog>
    </>
  );
}

function SaveVersion({ strategy }: { strategy: Strategy }) {
  const save = useCreateStrategyVersion(strategy.strategy_id);
  const { keyFor } = useIdempotencyKey();
  const spec = strategy.draft_spec;
  return (
    <div className="space-y-3 text-sm">
      <p>A test runs on a saved version, so its result always belongs to exact rules.</p>
      <FormError error={save.error} />
      <Button variant="primary" busy={save.isPending} disabled={!spec} onClick={() => spec && save.mutate({ body: { spec }, key: keyFor({ spec }) })}>
        Save version 1
      </Button>
    </div>
  );
}

function ChangeRules({ strategy, onDone }: { strategy: Strategy; onDone: () => void }) {
  const templates = useStrategyTemplates();
  const save = useCreateStrategyVersion(strategy.strategy_id);
  const { keyFor } = useIdempotencyKey();
  if (templates.isPending) return <Loading label="Loading the form" />;
  if (templates.isError) return <Failure error={templates.error} onRetry={() => void templates.refetch()} what="the form" />;
  const spec = strategy.draft_spec as Spec | null | undefined;
  const template = templateOf(templates.data.items, strategy.kind, spec);
  if (!template || !spec) return <p className="text-sm">These rules cannot be changed here. Create a new strategy instead.</p>;
  // Offer only the values these rules have: rules written in words can differ from the template.
  const own = { ...template, parameters: template.parameters.filter((item) => item.path === "interval" || item.path.startsWith("risk.") || hasPath(spec, item.path)) };
  return (
    <SpecForm
      template={own}
      initial={spec}
      options={templates.data}
      goalNeeded={false}
      saving={save.isPending}
      saveError={save.error}
      saveLabel="Save as a new version"
      canSave
      onSave={(preview) => preview.spec && save.mutate({ body: { spec: preview.spec }, key: keyFor(preview.spec) }, { onSuccess: onDone })}
      onBack={onDone}
    >
      <p className="text-sm text-fg-muted">New rules have no evidence yet, whatever the old version showed. Earlier tests stay with the old version.</p>
    </SpecForm>
  );
}

/** The template the rules came from. Several can be of one kind; what they buy and the indicators tell them apart. */
function templateOf(templates: ReadonlyArray<Schemas["StrategyTemplate"]>, kind: Strategy["kind"], spec: Spec | null | undefined) {
  const sameKind = templates.filter((item) => item.kind === kind);
  const alike = sameKind.filter((item) => boughtBy(item.spec) === boughtBy(spec));
  return alike.find((item) => indicatorsOf(item.spec) === indicatorsOf(spec)) ?? alike[0] ?? sameKind[0];
}

/** The kind of contract the rules buy, or nothing when they buy the instrument itself. */
function boughtBy(spec: Spec | null | undefined): string {
  return (spec?.contracts as { kind?: string } | null | undefined)?.kind ?? "";
}

/** The names and types of the indicators the rules use, in a fixed order. */
function indicatorsOf(spec: Spec | null | undefined): string {
  const params = spec?.params as { indicators?: Record<string, { type?: string }> } | undefined;
  return Object.entries(params?.indicators ?? {})
    .map(([name, item]) => `${name}:${item.type}`)
    .sort()
    .join(",");
}

function hasPath(spec: Spec, path: string): boolean {
  let at: unknown = spec;
  for (const name of path.split(".")) {
    if (typeof at !== "object" || at === null || !(name in at)) return false;
    at = (at as Spec)[name];
  }
  return true;
}

function Suspend({ strategy, onDone }: { strategy: Strategy; onDone: () => void }) {
  const suspend = useSuspendStrategy(strategy.strategy_id);
  const { keyFor } = useIdempotencyKey();
  return (
    <div className="space-y-4 text-sm">
      <p>Bots that use “{strategy.name}” stop opening new positions. This cannot be undone here.</p>
      <FormError error={suspend.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Keep it</Button>
        <Button variant="danger" busy={suspend.isPending} onClick={() => suspend.mutate(keyFor(strategy.strategy_id), { onSuccess: onDone })}>
          Suspend strategy
        </Button>
      </div>
    </div>
  );
}

const backtestColumns = (strategy: Strategy): ReadonlyArray<Column<Backtest>> => [
  {
    key: "when",
    header: "Started",
    primary: true,
    cell: (test) => (
      <Link href={`/strategies/backtests/${test.backtest_id}`} className="num font-semibold text-accent-text hover:underline">
        {formatDateTime(test.created_at)}
      </Link>
    ),
  },
  {
    key: "rules",
    header: "Rules and kind",
    cell: (test) => `Version ${versionOf(strategy, test) ?? "?"}, ${test.request.mode === "WALK_FORWARD" ? "walk-forward" : "single run"}`,
  },
  {
    key: "result",
    header: "Result",
    cell: (test) =>
      test.assessment ? (
        <Badge tone={VERDICT_TONE[test.assessment.verdict]}>{VERDICT[test.assessment.verdict]}</Badge>
      ) : (
        <Badge tone={test.status === "FAILED" ? "negative" : "neutral"}>{BACKTEST_STATUS[test.status]}</Badge>
      ),
  },
  {
    key: "net",
    header: "After costs",
    numeric: true,
    cell: (test) => {
      const judged = test.out_of_sample ?? test.in_sample;
      return judged ? <span className="whitespace-nowrap"><PnlText value={judged.net_pnl} /></span> : <span className="text-fg-muted">None</span>;
    },
  },
];

function BacktestsCard({ strategy }: { strategy: Strategy }) {
  const tests = useBacktests(strategy.strategy_id);
  const rows = tests.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Card title="Tests so far" flush aside={<SimulatedBadge />}>
      {tests.isPending ? (
        <Loading label="Loading tests" />
      ) : tests.isError ? (
        <Failure error={tests.error} onRetry={() => void tests.refetch()} what="tests" />
      ) : rows.length === 0 ? (
        <Empty title="Not tested yet">Every test is kept, also the ones that went badly.</Empty>
      ) : (
        <>
          <SharingNotice text={rows.find((row) => row.sharing_notice)?.sharing_notice} className="px-4 pb-3" />
          <DataList caption="Tests so far" columns={backtestColumns(strategy)} rows={rows} rowKey={(row) => row.backtest_id} />
        </>
      )}
      {tests.hasNextPage ? (
        <div className="flex justify-center border-t border-line p-3">
          <Button size="sm" busy={tests.isFetchingNextPage} onClick={() => void tests.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
    </Card>
  );
}

/** Midnight UTC at the start of a day, as the date fields give it. */
export const dayStart = (day: string) => `${day}T00:00:00Z`;
export function daysAgo(days: number): string {
  return new Date(Date.now() - days * 86_400_000).toISOString().slice(0, 10);
}

function BacktestForm({ version, heldOut }: { version: Schemas["StrategyVersion"]; heldOut: boolean }) {
  const router = useRouter();
  // A rebalancing strategy names its instruments in its rules; any other is tested on one.
  const weights = readWeights(version.spec as Spec);
  const goal = readGoal(version.spec as Spec);
  const assetClasses = useGoalMarket(goal);
  const [picked, setPicked] = useState<string | null>(null);
  const instrumentIds = weights ? Object.keys(weights) : picked ? [picked] : [];
  const instrument = useInstrument(instrumentIds[0] ?? "");
  const models = useCostModels();
  const [from, setFrom] = useState(() => daysAgo(730));
  const [to, setTo] = useState(() => daysAgo(0));
  const [capital, setCapital] = useState(goal?.capital.amount ?? "100000");
  const [mode, setMode] = useState<"WALK_FORWARD" | "SINGLE">("WALK_FORWARD");
  const [folds, setFolds] = useState("4");
  const [holdout, setHoldout] = useState("");
  const [model, setModel] = useState("");
  const create = useCreateBacktest();
  const { keyFor, reset } = useIdempotencyKey();

  const rules = instrument.data;
  const fitting = (models.data ?? []).filter((item) => rules && item.currency === rules.quote_currency && item.asset_classes.includes(rules.asset_class));
  const cost = fitting.find((item) => item.version === model) ?? fitting[0];
  const capitalOk = isPositiveDecimal(plainDecimal(capital));
  const foldsOk = mode === "SINGLE" || (/^\d{1,2}$/.test(folds) && Number.parseInt(folds, 10) >= 2 && Number.parseInt(folds, 10) <= 50);
  const datesOk = from !== "" && to !== "" && from < to;
  const holdoutOk = holdout === "" || (holdout > from && holdout < to);
  const ready = rules && cost && capitalOk && foldsOk && datesOk && holdoutOk;

  function start(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    const body: Schemas["BacktestRequest"] = {
      strategy_version_id: version.strategy_version_id,
      instrument_ids: instrumentIds,
      from: dayStart(from),
      to: dayStart(to),
      initial_capital: { amount: plainDecimal(capital), currency: rules.quote_currency },
      cost_model_version: cost.version,
      mode,
      ...(mode === "WALK_FORWARD" ? { walk_forward_folds: Number.parseInt(folds, 10) } : {}),
      ...(holdout ? { holdout_from: dayStart(holdout) } : {}),
      seed: 0,
    };
    create.mutate(
      { body, key: keyFor(body) },
      {
        onSuccess(test) {
          reset();
          router.push(`/strategies/backtests/${test.backtest_id}`);
        },
      },
    );
  }

  return (
    <form onSubmit={start} className="space-y-4" noValidate>
      {weights ? (
        <div className="text-sm">
          <p className="font-medium">Instruments</p>
          <ul className="mt-1 space-y-1">
            {instrumentIds.map((id) => (
              <li key={id}>
                <InstrumentName id={id} />
              </li>
            ))}
          </ul>
        </div>
      ) : picked ? (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-line px-3 py-2 text-sm">
          <InstrumentName id={picked} />
          <Button size="sm" variant="ghost" onClick={() => setPicked(null)}>
            Change
          </Button>
        </div>
      ) : (
        <InstrumentPicker assetClasses={assetClasses} onPick={setPicked} />
      )}
      <div className="grid grid-cols-2 gap-3">
        <TextField label="From" type="date" value={from} onChange={(event) => setFrom(event.target.value)} />
        <TextField label="To" type="date" value={to} error={datesOk ? undefined : "Must be after From."} onChange={(event) => setTo(event.target.value)} />
      </div>
      <TextField
        label={`Starting money${rules ? ` (${rules.quote_currency})` : ""}`}
        inputMode="decimal"
        value={capital}
        error={capitalOk ? undefined : "Enter a number above zero."}
        onChange={(event) => setCapital(event.target.value)}
      />
      <SelectField
        label="Kind of test"
        hint={
          mode === "WALK_FORWARD"
            ? "Tunes on one stretch and judges on the next, which it has not seen. Only this can count as evidence."
            : "One run over the whole period. Quick, but it proves nothing about data it has not seen."
        }
        value={mode}
        onChange={(event) => setMode(event.target.value === "SINGLE" ? "SINGLE" : "WALK_FORWARD")}
      >
        <option value="WALK_FORWARD">Walk-forward</option>
        <option value="SINGLE">Single run</option>
      </SelectField>
      {mode === "WALK_FORWARD" ? (
        <TextField
          label="Number of steps"
          inputMode="numeric"
          value={folds}
          error={foldsOk ? undefined : "Enter a whole number from 2 to 50."}
          onChange={(event) => setFolds(event.target.value)}
        />
      ) : null}
      {rules && models.isSuccess && !cost ? (
        <p role="status" className="text-sm text-warning">
          No cost model covers this instrument, so it cannot be tested.
        </p>
      ) : null}
      {cost ? (
        <>
          <SelectField label="Costs to assume" value={cost.version} onChange={(event) => setModel(event.target.value)}>
            {fitting.map((item) => (
              <option key={item.version} value={item.version}>
                {item.title}
              </option>
            ))}
          </SelectField>
          <details className="text-xs text-fg-muted">
            <summary className="cursor-pointer font-medium">What this assumes</summary>
            <ul className="mt-1 list-disc space-y-1 pl-5">
              {cost.assumptions.map((line) => (
                <li key={line}>{line}</li>
              ))}
              {cost.source_note ? <li>{cost.source_note}</li> : null}
            </ul>
          </details>
        </>
      ) : null}
      {heldOut ? null : (
        <TextField
          label="Hold back prices from (optional)"
          type="date"
          value={holdout}
          error={holdoutOk ? undefined : "Must be between From and To."}
          hint="Keeps the newest prices unseen for a final check. Once set, no test of this strategy can read them."
          onChange={(event) => setHoldout(event.target.value)}
        />
      )}
      <FormError error={create.error ?? models.error} />
      <Button type="submit" variant="primary" className="w-full" busy={create.isPending} disabled={!ready}>
        Run the test
      </Button>
      {instrumentIds.length === 0 ? <p className="text-center text-xs text-fg-muted">Choose an instrument first.</p> : null}
    </form>
  );
}
