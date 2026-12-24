"use client";

import type { Schemas } from "@aadhi/contracts";
import { Decimal } from "@aadhi/sdk";
import { useState } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, Stat } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Dialog } from "@/components/ui/dialog";
import { MoneyText } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { cohortText, ABSENCE, ACCOUNT_KIND, COST_COMPONENT, COST_SOURCE, FEE_BASIS, copy, humanize } from "@/lib/copy";
import { formatDateTime, formatQuantity } from "@/lib/format";
import { useCostReports, useCostSummary } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";

type Report = Schemas["TcaReport"];
type Summary = Schemas["TcaSummary"];
type Total = Schemas["TcaTotal"];
type Cohort = Schemas["TcaCohort"];
type Schedule = Schemas["FeeScheduleRef"];

/** The service sends a zero total when it knows no charge, so the source decides, not the figure. */
const costsKnown = (report: Report) => report.cost_source === "RECORDED" || report.cost_source === "SCHEDULE_ESTIMATE";

/** The same for a total or a group: with no order of known charges there is no rate, and its zero means nothing. */
const someKnown = (without: number | undefined, bps: string | null | undefined) => without === 0 || Boolean(bps);

function LeftOut({ count }: { count: number }) {
  if (count === 0) return null;
  return (
    <span className="block text-xs text-warning">
      {count === 1 ? "1 order with unknown charges is not included." : `${count} orders with unknown charges are not included.`}
    </span>
  );
}

function Muted({ children }: { children: string }) {
  return <span className="text-fg-muted">{children}</span>;
}

function reasonFor(report: Report, field: string): string {
  const reason = report.absences?.find((absence) => absence.field === field)?.reason;
  return reason ? ABSENCE[reason] : "Not known";
}

function Bps({ value }: { value: string }) {
  return (
    <span className="num">
      {formatQuantity(value)} <span className="text-xs text-fg-muted">bps</span>
    </span>
  );
}

/** Shown beside every charge: where it comes from, and which list of rates it used. */
function CostSourceBadge({ report }: { report: Report }) {
  const source = report.cost_source ?? "NONE";
  return (
    <span className="flex flex-col items-start gap-0.5 max-md:items-end">
      <Badge tone={source === "RECORDED" ? "neutral" : "warning"}>{COST_SOURCE[source]}</Badge>
      {report.fee_schedule ? <span className="num text-xs text-fg-muted">{report.fee_schedule.version}</span> : null}
    </span>
  );
}

export function CostsScreen() {
  const { account, isLoading, error, retry } = useAccount();
  if (isLoading) return <Loading rows={6} label="Loading the account" />;
  if (error) return <Failure error={error} onRetry={retry} what="accounts" />;
  if (!account) {
    return (
      <>
        <PageHeader title={copy.costs} />
        <Card>
          <Empty title="You have no account yet">Costs appear here once an account has trades.</Empty>
        </Card>
      </>
    );
  }
  return (
    <>
      <PageHeader title={copy.costs}>
        <span>{account.name}</span>
        <Badge>{ACCOUNT_KIND[account.kind]}</Badge>
        {account.simulated ? <SimulatedBadge /> : null}
      </PageHeader>
      <div className="space-y-4">
        <SummaryCards accountId={account.account_id} />
        <TradesCard key={account.account_id} accountId={account.account_id} />
      </div>
    </>
  );
}

function SummaryCards({ accountId }: { accountId: string }) {
  const summary = useCostSummary(accountId);
  if (summary.isPending) {
    return (
      <Card title="What trading cost">
        <Loading rows={4} label="Loading costs" />
      </Card>
    );
  }
  if (summary.isError) {
    return (
      <Card title="What trading cost">
        <Failure error={summary.error} onRetry={() => void summary.refetch()} what="costs" />
      </Card>
    );
  }
  const { data } = summary;
  const totals = data.totals ?? [];
  return (
    <>
      <Card title="What trading cost" aside={data.simulated ? <SimulatedBadge /> : null}>
        {totals.length === 0 ? (
          <Empty title="No costs yet">They appear after the first trade of this account.</Empty>
        ) : (
          <div className="space-y-6">
            {totals.map((total) => (
              <TotalBlock key={total.currency} total={total} orders={totals.length === 1 ? data.orders : undefined} />
            ))}
          </div>
        )}
        <SharingNotice text={data.sharing_notice} className="mt-4" />
        <Schedules summary={data} />
        {data.notice ? <p className="mt-4 text-xs text-fg-muted">{data.notice}</p> : null}
      </Card>
      {data.cohorts.length > 0 ? <CohortsCard summary={data} /> : null}
    </>
  );
}

function TotalBlock({ total, orders }: { total: Total; orders: number | undefined }) {
  const money = (amount: string) => ({ amount, currency: total.currency });
  const without = total.orders_without_costs ?? 0;
  const known = someKnown(total.orders_without_costs, total.explicit_cost_bps);
  const estimated = total.estimated_costs && !Decimal.from(total.estimated_costs).isZero ? total.estimated_costs : null;
  return (
    <div>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-5 md:grid-cols-4">
        <Stat
          label={`Charges in ${total.currency}`}
          hint={
            estimated || without > 0 ? (
              <>
                {estimated ? (
                  <span className="block">
                    <MoneyText value={money(estimated)} /> of this is an estimate, not confirmed.
                  </span>
                ) : null}
                <LeftOut count={without} />
              </>
            ) : undefined
          }
        >
          {known ? <MoneyText value={money(total.explicit_costs.total)} /> : <Muted>Not known</Muted>}
        </Stat>
        <Stat label="Traded value">
          <MoneyText value={money(total.turnover)} />
        </Stat>
        <Stat label="Charges against traded value" hint="100 bps is 1%.">
          {total.explicit_cost_bps ? <Bps value={total.explicit_cost_bps} /> : <Muted>Not known</Muted>}
        </Stat>
        {orders === undefined ? null : <Stat label="Orders counted">{orders}</Stat>}
      </dl>
      <Breakdown costs={total.explicit_costs} />
    </div>
  );
}

/** Each charge on its own line. One the source did not give is left out, not shown as zero. */
function Breakdown({ costs }: { costs: Schemas["CostBreakdown"] }) {
  const parts = (Object.keys(COST_COMPONENT) as Array<keyof typeof COST_COMPONENT>).flatMap((name) => {
    const amount = costs[name];
    return amount === undefined || amount === null ? [] : [{ name, amount }];
  });
  return (
    <dl className="mt-4 grid gap-x-8 gap-y-1 text-sm md:grid-cols-2">
      {parts.map(({ name, amount }) => (
        <div key={name} className="flex justify-between gap-4 border-b border-line py-1">
          <dt className="text-fg-muted">{COST_COMPONENT[name]}</dt>
          <dd>
            <MoneyText value={{ amount, currency: costs.currency }} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

function ScheduleNote({ schedule }: { schedule: Schedule }) {
  // The address comes from the service. Only a web address becomes a link.
  const link = schedule.source_url?.startsWith("https://") ? schedule.source_url : null;
  return (
    <div className="text-sm">
      <p className="flex flex-wrap items-center gap-2">
        <span className="num font-medium">{schedule.version}</span>
        <Badge tone="warning">{FEE_BASIS[schedule.basis]}</Badge>
      </p>
      <p className="mt-1 text-fg-muted">{schedule.description}</p>
      {link ? (
        <a href={link} target="_blank" rel="noopener noreferrer" className="text-accent-text hover:underline">
          Open the published rates
        </a>
      ) : null}
    </div>
  );
}

function Schedules({ summary }: { summary: Summary }) {
  const schedules = summary.fee_schedules ?? [];
  if (schedules.length === 0) return null;
  return (
    <div role="note" className="mt-4 space-y-3 rounded-lg bg-muted p-3">
      <p className="text-sm font-medium">Estimated charges use these rates. Your contract note is the authority.</p>
      {schedules.map((schedule) => (
        <ScheduleNote key={schedule.version} schedule={schedule} />
      ))}
    </div>
  );
}

function CohortsCard({ summary }: { summary: Summary }) {
  const columns: ReadonlyArray<Column<Cohort>> = [
    { key: "group", header: "Group", primary: true, cell: (cohort) => cohortText(cohort.cohort) },
    { key: "orders", header: "Orders", numeric: true, cell: (cohort) => cohort.orders },
    {
      key: "turnover",
      header: "Traded value",
      numeric: true,
      cell: (cohort) => (cohort.turnover ? <MoneyText value={cohort.turnover} /> : <Muted>Not known</Muted>),
    },
    {
      key: "charges",
      header: "Charges",
      numeric: true,
      cell: (cohort) =>
        cohort.total_explicit_costs && someKnown(cohort.orders_without_costs, cohort.explicit_cost_bps) ? (
          <span>
            <MoneyText value={cohort.total_explicit_costs} />
            <LeftOut count={cohort.orders_without_costs ?? 0} />
          </span>
        ) : (
          <Muted>Not known</Muted>
        ),
    },
    {
      key: "bps",
      header: "Charges (bps)",
      numeric: true,
      cell: (cohort) => (cohort.explicit_cost_bps ? <Bps value={cohort.explicit_cost_bps} /> : <Muted>Not known</Muted>),
    },
    {
      key: "shortfall",
      header: "Average shortfall",
      numeric: true,
      cell: (cohort) =>
        cohort.average_shortfall_bps ? (
          <span>
            <Bps value={cohort.average_shortfall_bps} />
            <span className="block text-xs text-fg-muted">over {cohort.orders_with_shortfall ?? 0} {cohort.orders_with_shortfall === 1 ? "order" : "orders"}</span>
          </span>
        ) : (
          <Muted>Not measured</Muted>
        ),
    },
  ];
  return (
    <Card title="Comparable groups" flush>
      <DataList caption="Comparable groups" columns={columns} rows={summary.cohorts} rowKey={(cohort) => cohort.cohort} />
      <div className="space-y-2 border-t border-line px-4 py-3">
        <SharingNotice text={summary.sharing_notice} />
        <p className="text-xs text-fg-muted">{summary.denominator_policy}</p>
      </div>
    </Card>
  );
}

function TradesCard({ accountId }: { accountId: string }) {
  const reports = useCostReports(accountId);
  const rows = reports.data?.pages.flatMap((page) => page.items) ?? [];
  const [open, setOpen] = useState<Report | null>(null);
  const columns: ReadonlyArray<Column<Report>> = [
    {
      key: "instrument",
      header: "Order",
      primary: true,
      cell: (report) => (
        <span className="flex flex-wrap items-center gap-2">
          {report.side === "BUY" ? "Buy" : "Sell"} <span className="num">{formatQuantity(report.executed_quantity)}</span>
          {report.instrument_id ? <InstrumentName id={report.instrument_id} /> : null}
          {report.simulated ? <SimulatedBadge /> : null}
          <SharingNotice text={report.sharing_notice} className="w-full" />
        </span>
      ),
    },
    {
      key: "when",
      header: "Traded",
      cell: (report) =>
        report.first_executed_at ? <span className="num">{formatDateTime(report.first_executed_at)}</span> : <Muted>Not filled</Muted>,
    },
    {
      key: "charges",
      header: "Charges",
      numeric: true,
      cell: (report) =>
        costsKnown(report) ? (
          <MoneyText value={{ amount: report.explicit_costs.total, currency: report.explicit_costs.currency }} />
        ) : (
          <Muted>Not known</Muted>
        ),
    },
    { key: "source", header: "Source of the charges", cell: (report) => <CostSourceBadge report={report} /> },
    {
      key: "shortfall",
      header: "Shortfall",
      numeric: true,
      cell: (report) =>
        report.implementation_shortfall_bps ? (
          <Bps value={report.implementation_shortfall_bps} />
        ) : (
          <Muted>{reasonFor(report, "implementation_shortfall")}</Muted>
        ),
    },
    {
      key: "more",
      header: "",
      cell: (report) => (
        <Button size="sm" onClick={() => setOpen(report)}>
          Details
        </Button>
      ),
    },
  ];
  return (
    <Card title="Cost of each order" flush>
      {reports.isPending ? (
        <Loading rows={5} label="Loading the cost of each order" />
      ) : reports.isError ? (
        <Failure error={reports.error} onRetry={() => void reports.refetch()} what="the cost of each order" />
      ) : rows.length === 0 ? (
        <Empty title="No order has been analysed yet" />
      ) : (
        <DataList caption="Cost of each order" columns={columns} rows={rows} rowKey={(report) => report.tca_id} />
      )}
      {reports.hasNextPage ? (
        <div className="flex justify-center border-t border-line p-3">
          <Button size="sm" busy={reports.isFetchingNextPage} onClick={() => void reports.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
      <Dialog open={open !== null} onClose={() => setOpen(null)} title="What this order cost">
        {open ? <Details report={open} /> : null}
      </Dialog>
    </Card>
  );
}

function Details({ report }: { report: Report }) {
  const known = costsKnown(report);
  const { explicit_costs: costs } = report;
  const measured = [
    { label: "Price moved before filling", field: "arrival_slippage", value: report.arrival_slippage },
    { label: "Cost of the part not filled", field: "opportunity_cost", value: report.opportunity_cost },
    { label: "Total shortfall", field: "implementation_shortfall", value: report.implementation_shortfall },
  ];
  return (
    <div className="space-y-4 text-sm">
      <p className="flex flex-wrap items-center gap-2 font-medium">
        {report.side === "BUY" ? "Buy" : "Sell"} <span className="num">{formatQuantity(report.executed_quantity)}</span>
        {report.instrument_id ? <InstrumentName id={report.instrument_id} /> : null}
        {report.simulated ? <SimulatedBadge /> : null}
      </p>
      <SharingNotice text={report.sharing_notice} />
      <section>
        <div className="flex items-start justify-between gap-4">
          <h3 className="font-semibold">Charges</h3>
          <CostSourceBadge report={report} />
        </div>
        {known ? (
          <>
            <Breakdown costs={costs} />
            <p className="mt-2 flex justify-between font-semibold">
              <span>Total</span>
              <MoneyText value={{ amount: costs.total, currency: costs.currency }} />
            </p>
          </>
        ) : (
          <p className="mt-2 text-fg-muted">The charges of this order are not known. They are not zero.</p>
        )}
        {report.fee_schedule ? (
          <div className="mt-3">
            <ScheduleNote schedule={report.fee_schedule} />
          </div>
        ) : null}
      </section>
      <section>
        <h3 className="font-semibold">Against the market price when the order was placed</h3>
        <p className="text-xs text-fg-muted">A positive amount is a cost to you. A negative amount is in your favour.</p>
        <dl className="mt-2 space-y-1">
          {measured.map(({ label, field, value }) => (
            <div key={field} className="flex justify-between gap-4">
              <dt className="text-fg-muted">{label}</dt>
              <dd>{value ? <MoneyText value={value} /> : <Muted>{reasonFor(report, field)}</Muted>}</dd>
            </div>
          ))}
        </dl>
      </section>
      {report.assumptions?.length ? (
        <section>
          <h3 className="font-semibold">What was assumed</h3>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-fg-muted">
            {report.assumptions.map((assumption) => (
              <li key={assumption}>{assumption}</li>
            ))}
          </ul>
        </section>
      ) : null}
      <p className="text-xs text-fg-muted">
        {humanize(report.coverage)}. Calculated <span className="num">{formatDateTime(report.calculated_at)}</span>, model{" "}
        {report.model_version}.
      </p>
    </div>
  );
}
