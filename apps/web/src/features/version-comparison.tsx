"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft } from "lucide-react";
import type { Route } from "next";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { SelectField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { EVALUATION_STATUS, VERDICT, copy } from "@/lib/copy";
import { useStrategy, useVersionComparison } from "@/lib/queries";
import { parameterName, readableSummary } from "@/lib/spec";
import { MEASURES } from "./backtest";
import { InstrumentName } from "./instrument-name";
import { VERDICT_TONE } from "./strategies";

type Comparison = Schemas["StrategyVersionComparison"];
type Evidence = Schemas["StrategyVersionEvidence"];
type Change = Schemas["StrategyVersionChange"];

export function VersionComparisonScreen({ strategyId }: { strategyId: string }) {
  const strategy = useStrategy(strategyId);
  return (
    <>
      <Link href={`/strategies/${strategyId}`} className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0">
        <ArrowLeft aria-hidden="true" className="size-4" />
        {strategy.data?.name ?? copy.strategies}
      </Link>
      <PageHeader title="Compare versions">
        <span>What changed, what the tests showed, and what to look at first.</span>
      </PageHeader>
      {strategy.isPending ? (
        <Loading rows={6} label="Loading the strategy" />
      ) : strategy.isError ? (
        <Failure error={strategy.error} onRetry={() => void strategy.refetch()} what="this strategy" />
      ) : strategy.data.versions.length < 2 ? (
        <Card>
          <Empty title="Only one version so far">Change the rules to save a second one.</Empty>
        </Card>
      ) : (
        <Chosen strategyId={strategyId} versions={strategy.data.versions} />
      )}
    </>
  );
}

function Chosen({ strategyId, versions }: { strategyId: string; versions: readonly Schemas["StrategyVersion"][] }) {
  const [from, setFrom] = useState(versions.at(-2)?.strategy_version_id ?? "");
  const [to, setTo] = useState(versions.at(-1)?.strategy_version_id ?? "");
  const query = useVersionComparison(strategyId, from, to);
  const place = (id: string) => versions.findIndex((item) => item.strategy_version_id === id);
  const options = (list: readonly Schemas["StrategyVersion"][]) =>
    list.map((item) => (
      <option key={item.strategy_version_id} value={item.strategy_version_id}>
        Version {item.version}
      </option>
    ));
  return (
    <div className="space-y-4">
      <div className="grid max-w-md grid-cols-2 gap-3">
        <SelectField label="Earlier version" value={from} onChange={(event) => setFrom(event.target.value)}>
          {options(versions.slice(0, place(to)))}
        </SelectField>
        <SelectField label="Later version" value={to} onChange={(event) => setTo(event.target.value)}>
          {options(versions.slice(place(from) + 1))}
        </SelectField>
      </div>
      {query.isPending ? (
        <Loading rows={6} label="Comparing" />
      ) : query.isError ? (
        <Failure error={query.error} onRetry={() => void query.refetch()} what="the comparison" />
      ) : (
        <Result data={query.data} />
      )}
    </div>
  );
}

function Result({ data }: { data: Comparison }) {
  return (
    <>
      <SharingNotice text={data.sharing_notice} />
      {data.review_cues.length > 0 ? (
        <Card title="Look at this first">
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {data.review_cues.map((cue) => (
              <li key={cue.code}>{cue.text}</li>
            ))}
          </ul>
          <p className="mt-3 text-xs text-fg-muted">Worked out by fixed rules. None of it says that one version is better.</p>
        </Card>
      ) : null}
      <Card title="What changed" flush>
        {data.changes.length === 0 ? (
          <Empty title="The rules are the same" />
        ) : (
          <DataList caption="What changed" columns={changeColumns(data)} rows={data.changes} rowKey={(change) => change.path} />
        )}
      </Card>
      <Results data={data} />
      <div className="grid gap-4 md:grid-cols-2">
        {[data.from, data.to].map((side) => (
          <Card key={side.strategy_version_id} title={`Version ${side.version} in words`}>
            <p className="text-sm">{readableSummary(side.summary)}</p>
          </Card>
        ))}
      </div>
    </>
  );
}

const TUNABLE = /^tunable\./;

/** The changed value's name in words. A weight names its instrument. */
function ChangeName({ path }: { path: string }) {
  const instrument = /\b(ins_[0-9a-z]{26})$/.exec(path)?.[1];
  if (instrument) {
    return (
      <>
        Share of <InstrumentName id={instrument} />
      </>
    );
  }
  if (TUNABLE.test(path)) return `Values to try for ${parameterName(path.replace(TUNABLE, ""))}`;
  const name = parameterName(path).replace(/ pct$/, " (%)");
  return name.charAt(0).toUpperCase() + name.slice(1);
}

/** A list arrives as JSON text: "[10,20]" reads "10, 20". */
const valueText = (value: string | null | undefined) => (value == null ? "Not set" : /^\[[^[\]{}]*\]$/.test(value) ? value.slice(1, -1).replaceAll('"', "").replaceAll(",", ", ") : value);

const changeColumns = (data: Comparison): ReadonlyArray<Column<Change>> => [
  { key: "what", header: "What", primary: true, cell: (change) => <ChangeName path={change.path} /> },
  { key: "before", header: `Version ${data.from.version}`, numeric: true, cell: (change) => <span className="break-words">{valueText(change.before)}</span> },
  { key: "after", header: `Version ${data.to.version}`, numeric: true, cell: (change) => <span className="break-words">{valueText(change.after)}</span> },
];

const JUDGED_ON = { OUT_OF_SAMPLE: "Prices it was not tuned on", IN_SAMPLE_ONLY: "Prices it may have been shaped on" } as const;

const EVIDENCE: ReadonlyArray<{ label: string; cell: (side: Evidence) => ReactNode }> = [
  {
    label: "Newest test",
    cell: (side) =>
      side.backtest_id ? (
        <Link href={`/strategies/backtests/${side.backtest_id}`} className="text-accent-text hover:underline">
          See the test<span className="sr-only"> of version {side.version}</span>
        </Link>
      ) : (
        "Not tested"
      ),
  },
  { label: "Research check", cell: (side) => (side.verdict ? <Badge tone={VERDICT_TONE[side.verdict]}>{VERDICT[side.verdict]}</Badge> : "None") },
  { label: "Judged on", cell: (side) => (side.judged_on ? JUDGED_ON[side.judged_on] : "None") },
  {
    label: "Final check on unseen prices",
    cell: (side) =>
      side.evaluation_id ? (
        <Link href={`/strategies/evaluations/${side.evaluation_id}` as Route} className="text-accent-text hover:underline">
          {EVALUATION_STATUS[side.evaluation_status as keyof typeof EVALUATION_STATUS] ?? "See the check"}
        </Link>
      ) : (
        "None"
      ),
  },
];

function Results({ data }: { data: Comparison }) {
  const sides = [data.from, data.to];
  const rows = [
    ...EVIDENCE,
    ...(sides.some((side) => side.metrics)
      ? MEASURES.map(({ label, cell }) => ({ label, cell: (side: Evidence) => (side.metrics ? cell(side.metrics) : "None") }))
      : []),
  ];
  return (
    <Card title="What the tests showed" flush aside={data.simulated ? <SimulatedBadge /> : null}>
      {!data.results_comparable && sides.every((side) => side.metrics) ? (
        <p role="note" className="border-b border-line bg-warning-soft px-4 py-2 text-sm text-warning">
          These tests used different settings. Do not set their figures against each other.
        </p>
      ) : null}
      <DataList
        caption="What the tests showed"
        columns={[
          { key: "measure", header: "Measure", primary: true, cell: (row) => row.label },
          ...sides.map((side) => ({ key: side.strategy_version_id, header: `Version ${side.version}`, numeric: true, cell: (row: (typeof rows)[number]) => row.cell(side) })),
        ]}
        rows={rows}
        rowKey={(row) => row.label}
      />
    </Card>
  );
}
