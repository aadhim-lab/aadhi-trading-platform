"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState, type FormEvent } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { SelectField, TextField } from "@/components/ui/field";
import { FileLink } from "@/components/ui/file-link";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { REPORT_KIND, REPORT_STATUS, copy } from "@/lib/copy";
import { formatDateTime } from "@/lib/format";
import { useCreateReport, useReports } from "@/lib/queries";

type Report = Schemas["Report"];
type Account = Schemas["Account"];

/** The kinds the ledger makes. The cost summary has its own screen. */
const KINDS = ["PNL", "TRADES", "LEDGER", "JOURNAL"] as const;
const KIND_HINT: Record<(typeof KINDS)[number], string> = {
  PNL: "Every closed quantity with what it cost, what it sold for and the gain or loss.",
  TRADES: "Every trade with its price, quantity and charges.",
  LEDGER: "Every movement of money and holdings, one line each.",
  JOURNAL: "The same movements grouped the way an accountant books them.",
};

export function ReportsScreen() {
  const { account, accounts, isLoading, error, retry } = useAccount();
  if (isLoading) return <Loading rows={6} label="Loading the account" />;
  if (error) return <Failure error={error} onRetry={retry} what="accounts" />;
  if (!account) {
    return (
      <>
        <PageHeader title={copy.reports} />
        <Card>
          <Empty title="You have no account yet">Reports are made from the trades of an account.</Empty>
        </Card>
      </>
    );
  }
  return (
    <>
      <PageHeader title={copy.reports}>Files of your trades, gains and ledger, to keep or to give to an accountant.</PageHeader>
      <div className="grid items-start gap-4 xl:grid-cols-[22rem_minmax(0,1fr)]">
        <Card title="Make a report" aside={account.simulated ? <SimulatedBadge /> : null}>
          <ReportForm key={account.account_id} account={account} />
        </Card>
        <ReportList accounts={accounts ?? []} />
      </div>
    </>
  );
}

/** Midnight UTC that ends a day, so the day a person chose is included. */
function dayAfter(day: string): string {
  return new Date(Date.parse(`${day}T00:00:00Z`) + 86_400_000).toISOString();
}

function ReportForm({ account }: { account: Account }) {
  const [kind, setKind] = useState<(typeof KINDS)[number]>("PNL");
  const [format, setFormat] = useState<"CSV" | "JSON">("CSV");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const create = useCreateReport();
  const { keyFor, reset } = useIdempotencyKey();
  const datesOk = !from || !to || from <= to;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!datesOk) return;
    const body: Schemas["ReportRequest"] = {
      kind,
      format,
      account_id: account.account_id,
      ...(from ? { from: `${from}T00:00:00Z` } : {}),
      ...(to ? { to: dayAfter(to) } : {}),
    };
    // A new key after each finished report: asking again later must include newer trades.
    create.mutate({ body, key: keyFor(body) }, { onSuccess: reset });
  }

  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      <p className="text-sm text-fg-muted">For {account.name}</p>
      <SelectField label="Report" hint={KIND_HINT[kind]} value={kind} onChange={(event) => setKind(KINDS.find((item) => item === event.target.value) ?? "PNL")}>
        {KINDS.map((item) => (
          <option key={item} value={item}>
            {REPORT_KIND[item]}
          </option>
        ))}
      </SelectField>
      <SelectField label="File type" value={format} onChange={(event) => setFormat(event.target.value === "JSON" ? "JSON" : "CSV")}>
        <option value="CSV">CSV, opens in a spreadsheet</option>
        <option value="JSON">JSON, for software</option>
      </SelectField>
      <div className="grid grid-cols-2 gap-3">
        <TextField label="First day" type="date" value={from} onChange={(event) => setFrom(event.target.value)} />
        <TextField
          label="Last day"
          type="date"
          value={to}
          error={datesOk ? undefined : "Must not be before the first day."}
          onChange={(event) => setTo(event.target.value)}
        />
      </div>
      <p className="text-xs text-fg-muted">Leave the days empty for everything. A day runs from midnight to midnight UTC.</p>
      <FormError error={create.error} />
      <Button type="submit" variant="primary" className="w-full" busy={create.isPending} disabled={!datesOk}>
        Make the report
      </Button>
    </form>
  );
}

function period(report: Report): string {
  // The end is the midnight after the last day, so step back into that day to name it.
  const last = report.to ? new Date(Date.parse(report.to) - 1).toISOString().slice(0, 10) : null;
  const first = report.from?.slice(0, 10);
  if (!first && !last) return "Everything";
  if (!first) return `Up to ${last}`;
  return last ? `${first} to ${last}` : `From ${first}`;
}

function File({ report }: { report: Report }) {
  if (report.status === "READY" && report.download_url) {
    const name = `${report.kind.toLowerCase()}-${report.report_id}.${report.format.toLowerCase()}`;
    return (
      <FileLink href={`/api/v1/reports/${report.report_id}/content`} name={name} label={`Download ${REPORT_KIND[report.kind]}, ${report.format}`}>
        {report.format}
      </FileLink>
    );
  }
  return <span className="text-fg-muted">{report.status === "READY" ? "Expired" : REPORT_STATUS[report.status]}</span>;
}

function columns(accounts: readonly Account[]): ReadonlyArray<Column<Report>> {
  return [
    {
      key: "kind",
      header: "Report",
      primary: true,
      cell: (report) => (
        <span className="flex flex-wrap items-center gap-2">
          <span className="font-semibold">{REPORT_KIND[report.kind]}</span>
          {report.simulated ? <SimulatedBadge /> : null}
          <SharingNotice text={report.sharing_notice} className="w-full" />
        </span>
      ),
    },
    { key: "account", header: "Account", cell: (report) => accounts.find((item) => item.account_id === report.account_id)?.name ?? "Another account" },
    { key: "period", header: "Period", cell: (report) => <span className="num">{period(report)}</span> },
    { key: "rows", header: "Lines", numeric: true, cell: (report) => report.row_count ?? "Not known" },
    {
      key: "made",
      header: "Made",
      cell: (report) => (
        <span className="num">
          {formatDateTime(report.created_at)}
          {report.expires_at && report.download_url ? <span className="block text-xs text-fg-muted">Kept until {formatDateTime(report.expires_at)}</span> : null}
        </span>
      ),
    },
    { key: "file", header: "File", cell: (report) => <File report={report} /> },
  ];
}

function ReportList({ accounts }: { accounts: readonly Account[] }) {
  const reports = useReports();
  const rows = reports.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Card title="Your reports" flush aside={rows.length > 0 ? <Badge>{rows.length}</Badge> : null}>
      {reports.isPending ? (
        <Loading label="Loading reports" />
      ) : reports.isError ? (
        <Failure error={reports.error} onRetry={() => void reports.refetch()} what="reports" />
      ) : rows.length === 0 ? (
        <Empty title="No reports yet">Choose what you need and make the first one.</Empty>
      ) : (
        <DataList caption="Your reports" columns={columns(accounts)} rows={rows} rowKey={(row) => row.report_id} />
      )}
      {reports.hasNextPage ? (
        <div className="flex justify-center border-t border-line p-3">
          <Button size="sm" busy={reports.isFetchingNextPage} onClick={() => void reports.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
    </Card>
  );
}
