"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { EquityChart } from "@/components/ui/equity-chart";
import { MoneyText, PnlText } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { BACKTEST_STATUS, DATA_SOURCE, SIDE, VERDICT, copy, humanize } from "@/lib/copy";
import { formatDateTime, formatPercent, formatQuantity } from "@/lib/format";
import { useBacktest, useEquityCurve, useStrategy } from "@/lib/queries";
import { parameterName } from "@/lib/spec";
import { InstrumentName } from "./instrument-name";
import { VERDICT_TONE, versionOf } from "./strategies";

type Backtest = Schemas["Backtest"];
type Metrics = Schemas["BacktestMetrics"];
type Fold = Schemas["BacktestFold"];
type Fill = Schemas["BacktestFill"];

export function BacktestScreen({ backtestId }: { backtestId: string }) {
  const query = useBacktest(backtestId);
  const strategy = useStrategy(query.data?.strategy_id ?? "");
  const data = query.data;
  const back = (
    <Link
      href={data?.strategy_id ? `/strategies/${data.strategy_id}` : "/strategies"}
      className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0"
    >
      <ArrowLeft aria-hidden="true" className="size-4" />
      {strategy.data?.name ?? copy.strategies}
    </Link>
  );
  if (query.isPending) {
    return (
      <>
        {back}
        <Loading rows={6} label="Loading the test" />
      </>
    );
  }
  if (query.isError) {
    return (
      <>
        {back}
        <Failure error={query.error} onRetry={() => void query.refetch()} what="this test" />
      </>
    );
  }
  const test = query.data;
  return (
    <>
      {back}
      <PageHeader title="Backtest">
        <Badge tone={test.status === "FAILED" ? "negative" : "neutral"}>{BACKTEST_STATUS[test.status]}</Badge>
        {test.simulated ? <SimulatedBadge /> : null}
        {test.request.instrument_ids.map((id) => (
          <InstrumentName key={id} id={id} />
        ))}
      </PageHeader>
      {test.status === "QUEUED" || test.status === "RUNNING" ? (
        <Card>
          <Loading rows={4} label="The test is running" />
          <p role="status" className="px-4 pb-2 text-sm text-fg-muted">
            {test.status === "QUEUED" ? "Waiting to start." : "Running."} It continues on the server if you leave this page.
          </p>
        </Card>
      ) : test.status === "SUCCEEDED" && test.in_sample ? (
        <Results test={test} inSample={test.in_sample} version={versionOf(strategy.data, test)} />
      ) : (
        <Card title="The test did not finish">
          <p role="alert" className="text-sm">
            {test.failure_reason ?? "No reason was given."}
          </p>
        </Card>
      )}
    </>
  );
}

function Results({ test, inSample, version }: { test: Backtest; inSample: Metrics; version: number | null }) {
  const { assessment } = test;
  const judged = test.out_of_sample ?? inSample;
  const attempts = test.attempts_before_this ?? 0;
  return (
    <div className="space-y-4">
      <SharingNotice text={test.sharing_notice} />
      {assessment ? (
        <Card title="What the evidence supports" aside={<Badge tone={VERDICT_TONE[assessment.verdict]}>{VERDICT[assessment.verdict]}</Badge>}>
          <p className="text-sm">{assessment.plain_reason}</p>
          {attempts > 0 ? (
            <p className="mt-2 text-sm text-warning">
              This strategy was tested {attempts} {attempts === 1 ? "time" : "times"} before. The more versions are tried, the more likely one
              looks good by luck.
            </p>
          ) : null}
        </Card>
      ) : null}
      <CurveCard backtestId={test.backtest_id} />
      <MetricsCard inSample={inSample} outOfSample={test.out_of_sample ?? null} />
      {test.folds && test.folds.length > 0 ? (
        <Card title="Step by step" flush>
          <DataList caption="Step by step" columns={FOLD_COLUMNS} rows={test.folds} rowKey={(fold) => String(fold.fold)} />
        </Card>
      ) : null}
      <Card title="How it was tested">
        <dl className="grid gap-x-8 gap-y-2 text-sm md:grid-cols-2">
          <Fact label="Period">
            {formatDateTime(test.request.from)} to {formatDateTime(test.effective_to ?? test.request.to)}
          </Fact>
          <Fact label="Rules tested">{version ? `Version ${version}` : "Not known"}</Fact>
          <Fact label="Starting money">
            <MoneyText value={test.request.initial_capital} />
          </Fact>
          <Fact label="Candle size">{test.interval ?? "Not recorded"}</Fact>
          <Fact label="Prices">{test.data_source ? DATA_SOURCE[test.data_source] : "Not recorded"}</Fact>
          <Fact label="Costs assumed">{test.cost_model?.title ?? test.request.cost_model_version}</Fact>
          <Fact label="Charges in total">
            <MoneyText value={judged.total_costs} />
          </Fact>
        </dl>
        {test.data_source === "SYNTHETIC" ? <MadeUpPrices /> : null}
        {test.fingerprint ? (
          <p className="mt-3 text-xs text-fg-muted">
            The same rules, prices and settings always give this result. Fingerprint <span className="num break-all">{test.fingerprint}</span>
          </p>
        ) : null}
      </Card>
    </div>
  );
}

export function MadeUpPrices() {
  return (
    <p className="mt-3 rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">
      These prices are made up by the platform for practice. The result says nothing about a real market.
    </p>
  );
}

export function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-line pb-2">
      <dt className="shrink-0 text-fg-muted">{label}</dt>
      <dd className="num text-right font-medium">{children}</dd>
    </div>
  );
}

const FILL_COLUMNS: ReadonlyArray<Column<Fill>> = [
  { key: "at", header: "When", primary: true, cell: (fill) => <span className="num">{formatDateTime(fill.at)}</span> },
  { key: "side", header: "Side", cell: (fill) => SIDE[fill.side] },
  { key: "quantity", header: "Quantity", numeric: true, cell: (fill) => formatQuantity(fill.quantity) },
  { key: "price", header: "Price", numeric: true, cell: (fill) => formatQuantity(fill.price) },
  { key: "costs", header: "Costs", numeric: true, cell: (fill) => formatQuantity(fill.costs) },
  { key: "reason", header: "Why", cell: (fill) => humanize(fill.reason) },
];

function CurveCard({ backtestId }: { backtestId: string }) {
  const curve = useEquityCurve(backtestId);
  const data = curve.data;
  return (
    <Card title="Account value over time" aside={data ? <span>{data.segment === "OUT_OF_SAMPLE" ? "Only the parts it was not tuned on" : "Data it may have been tuned on"}</span> : null}>
      {curve.isPending ? (
        <Loading rows={5} label="Loading the chart" />
      ) : curve.isError ? (
        <Failure error={curve.error} onRetry={() => void curve.refetch()} what="the chart" />
      ) : curve.data.points.length < 2 ? (
        <Empty title="Too little data for a chart" />
      ) : (
        <>
          <EquityChart points={curve.data.points} currency={curve.data.currency} label="Account value over the test, against buy and hold" />
          <details className="mt-3 text-sm">
            <summary className="cursor-pointer font-medium text-accent-text">
              Show the simulated trades ({curve.data.fills.length}
              {curve.data.fills_truncated ? ", the first ones only" : ""})
            </summary>
            <div className="mt-2 max-h-96 overflow-y-auto rounded-lg border border-line">
              <DataList caption="Simulated trades" columns={FILL_COLUMNS} rows={curve.data.fills} rowKey={(fill) => `${fill.at}:${fill.instrument_id}:${fill.side}:${fill.quantity}:${fill.price}:${fill.reason}`} />
            </div>
          </details>
        </>
      )}
    </Card>
  );
}

export const percent = (value: string | null | undefined) => (value ? formatPercent(value) : "Not known");

/** The rows of every table of results, each after costs unless it says otherwise. */
export const MEASURES: ReadonlyArray<{ label: string; cell: (metrics: Metrics) => ReactNode }> = [
  { label: "Profit or loss after costs", cell: (m) => <PnlText value={m.net_pnl} /> },
  { label: "Before costs", cell: (m) => <PnlText value={m.gross_pnl} /> },
  { label: "Costs", cell: (m) => <MoneyText value={m.total_costs} /> },
  { label: "Return", cell: (m) => percent(m.return_pct) },
  { label: "Likely range of the return (90%)", cell: (m) => (m.return_low_pct && m.return_high_pct ? `${formatPercent(m.return_low_pct)} to ${formatPercent(m.return_high_pct)}` : "Not known") },
  { label: "Buy and hold", cell: (m) => percent(m.benchmark_return_pct) },
  { label: "Cash", cell: (m) => percent(m.cash_return_pct) },
  { label: "If costs were doubled", cell: (m) => (m.stressed_net_pnl ? <PnlText value={m.stressed_net_pnl} /> : "Not known") },
  { label: "Largest fall from a peak", cell: (m) => percent(m.max_drawdown_pct) },
  { label: "Trades", cell: (m) => m.trades },
  { label: "Winning trades", cell: (m) => percent(m.win_rate_pct) },
];

function MetricsCard({ inSample, outOfSample }: { inSample: Metrics; outOfSample: Metrics | null }) {
  // Counted for each period on its own, so a page with both looks at both.
  const unpaid = [
    { where: "On data it had not seen", count: outOfSample?.unpaid_purchases ?? 0 },
    { where: outOfSample ? "On data it was tuned on" : "Whole period", count: inSample.unpaid_purchases ?? 0 },
  ].filter(({ count }) => count > 0);
  return (
    <Card title="Results" flush>
      <div className="relative overflow-x-auto">
        <table className="w-full text-sm">
          <caption className="sr-only">Results</caption>
          <thead>
            <tr className="border-b border-line text-xs text-fg-muted">
              <th scope="col" className="px-4 py-2 text-left font-medium">
                Measure
              </th>
              {outOfSample ? (
                <th scope="col" className="px-4 py-2 text-right font-medium">
                  On data it had not seen
                </th>
              ) : null}
              <th scope="col" className="px-4 py-2 text-right font-medium">
                {outOfSample ? "On data it was tuned on" : "Whole period"}
              </th>
            </tr>
          </thead>
          <tbody>
            {MEASURES.map(({ label, cell }) => (
              <tr key={label} className="border-b border-line last:border-0">
                <th scope="row" className="px-4 py-2 text-left font-normal text-fg-muted">
                  {label}
                </th>
                {outOfSample ? <td className="num px-4 py-2 text-right font-semibold">{cell(outOfSample)}</td> : null}
                <td className="num px-4 py-2 text-right">{cell(inSample)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {unpaid.map(({ where, count }) => (
        <p key={where} className="border-t border-line px-4 py-3 text-sm text-warning">
          {where}: {count} {count === 1 ? "time" : "times"} the rules wanted to buy and the money left did not pay for one lot. Those purchases are missing here, so this result says little
          about the rules.
        </p>
      ))}
    </Card>
  );
}

const day = (iso: string) => iso.slice(0, 10);

const FOLD_COLUMNS: ReadonlyArray<Column<Fold>> = [
  { key: "fold", header: "Step", primary: true, cell: (fold) => `Step ${fold.fold}` },
  { key: "train", header: "Tuned on", cell: (fold) => <span className="num">{`${day(fold.train_from)} to ${day(fold.train_to)}`}</span> },
  { key: "test", header: "Judged on", cell: (fold) => <span className="num">{`${day(fold.test_from)} to ${day(fold.test_to)}`}</span> },
  {
    key: "chosen",
    header: "Values chosen",
    cell: (fold) =>
      Object.entries(fold.chosen_parameters)
        .map(([path, value]) => `${parameterName(path)} ${String(value)}`)
        .join(", ") || "As written",
  },
  { key: "tuned", header: "Return tuned", numeric: true, cell: (fold) => percent(fold.train.return_pct) },
  { key: "unseen", header: "Return unseen", numeric: true, cell: (fold) => percent(fold.test.return_pct) },
];
