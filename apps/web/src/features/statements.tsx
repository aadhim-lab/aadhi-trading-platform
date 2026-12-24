"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft } from "lucide-react";
import type { Route } from "next";
import Link from "next/link";
import { useState } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { More } from "@/components/ui/more";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { RECONCILIATION, copy } from "@/lib/copy";
import { formatDateTime } from "@/lib/format";
import { useOutsideActivity, usePortfolio, useStatementComparison, useStatementComparisons } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";
import { StatementForm } from "./statement-form";

type Comparison = Schemas["StatementReconciliation"];
type Activity = Schemas["ExternalActivity"];

const STATEMENTS = "/portfolio/statements" as Route;

const ACTIVITY: Record<Activity["kind"], string> = {
  TRADE: "Trade made elsewhere",
  DEPOSIT: "Money paid in elsewhere",
  WITHDRAWAL: "Money taken out elsewhere",
  HOLDING_CHANGE: "Holding changed elsewhere",
};

const DIFFERENCE: Record<Schemas["StatementBreakKind"], string> = {
  TRADE_NOT_IN_LEDGER: "Trade missing from the books",
  TRADE_NOT_IN_STATEMENT: "Trade missing from the statement",
  TRADE_DIFFERS: "Trade differs",
  DUPLICATE_IN_STATEMENT: "Trade listed twice in the statement",
  POSITION_DIFFERS: "Holding differs",
  CASH_DIFFERS: "Cash differs",
};

const SETTLED: Record<Schemas["ExternalActivityResolution"], string> = {
  BOOKED: "The books now have this trade.",
  AGREES_AGAIN: "A later statement agrees with the books again.",
  NOT_IN_LATER_STATEMENT: "A later statement covers this time and does not list the trade, so the earlier statement is taken to have been wrong.",
};

const SECTION: Record<Schemas["StatementSection"], string> = { TRADES: "trades", POSITIONS: "holdings", CASH: "cash" };

/** On the portfolio: whether the books were ever compared with a statement, and how that ended. */
export function StatementsCard({ accountId }: { accountId: string }) {
  const portfolio = usePortfolio(accountId);
  if (!portfolio.data) return null;
  const status = portfolio.data.reconciliation_status;
  return (
    <Card
      title="Compared with a statement"
      aside={
        <Link href={STATEMENTS} className={buttonClass("secondary", "sm")}>
          {status === "NOT_APPLICABLE" ? "Compare a statement" : "See the comparisons"}
        </Link>
      }
    >
      <p className="text-sm">
        {status === "RECONCILED"
          ? "The newest statement agreed with the books in everything it was compared on."
          : status === "NOT_APPLICABLE"
            ? "These books have not been compared with a statement from the broker or venue yet."
            : status === "EXCEPTION"
              ? "The books and a statement differ, or a fill could not be booked yet. Nothing was changed to make them agree."
              : RECONCILIATION[status]}
      </p>
    </Card>
  );
}

export function StatementsScreen() {
  const { account, isLoading, error, retry } = useAccount();
  const [adding, setAdding] = useState(false);
  if (isLoading) return <Loading rows={6} label="Loading the account" />;
  if (error) return <Failure error={error} onRetry={retry} what="accounts" />;
  return (
    <>
      <Link href="/portfolio" className="mb-3 inline-flex items-center gap-1 text-sm font-medium text-accent-text hover:underline">
        <ArrowLeft aria-hidden="true" className="size-4" />
        {copy.portfolio}
      </Link>
      <PageHeader
        title="Statements"
        actions={
          account && !adding ? (
            <Button variant="primary" onClick={() => setAdding(true)}>
              Compare a statement
            </Button>
          ) : null
        }
      >
        {account ? <span>{account.name}</span> : null}
        {account?.simulated ? <SimulatedBadge /> : null}
      </PageHeader>
      {account ? (
        <div className="space-y-4" key={account.account_id}>
          {adding ? <StatementForm account={account} onDone={() => setAdding(false)} /> : null}
          <Standing accountId={account.account_id} paper={account.kind === "PAPER"} />
          <ComparisonsCard accountId={account.account_id} />
        </div>
      ) : (
        <Card>
          <Empty title="You have no account yet" />
        </Card>
      )}
    </>
  );
}

/** What stands open now, and what settles it. */
function Standing({ accountId, paper }: { accountId: string; paper: boolean }) {
  const portfolio = usePortfolio(accountId);
  const [closed, setClosed] = useState(false);
  const query = useOutsideActivity(accountId, closed ? "" : "OPEN");
  const rows = query.data?.pages.flatMap((page) => page.items) ?? [];
  const differs = portfolio.data?.reconciliation_status === "EXCEPTION";
  return (
    <Card
      title="Activity outside this platform"
      flush
      aside={
        <Button size="sm" variant="ghost" aria-pressed={closed} onClick={() => setClosed(!closed)}>
          {closed ? "Show only what is open" : "Show settled ones too"}
        </Button>
      }
    >
      {differs ? (
        <p role="status" className="border-b border-line bg-warning-soft px-4 py-3 text-sm text-warning">
          The books and what a statement or a fill says do not match.
          {paper
            ? " While a difference is open, new orders that add exposure are refused in this account. Orders that only reduce a position still pass."
            : ""}{" "}
          It is settled when a newer statement agrees with the books, when a missing trade is booked, or when a newer statement for the same time no longer lists the trade. This platform never changes its books
          to match.
        </p>
      ) : null}
      {query.isPending ? (
        <Loading rows={2} label="Loading activity outside the platform" />
      ) : query.isError ? (
        <Failure error={query.error} onRetry={() => void query.refetch()} what="activity outside the platform" />
      ) : rows.length === 0 ? (
        <Empty title={closed ? "Nothing found so far" : "Nothing open"}>
          Trades, money and holdings that a statement shows and this platform did not make are listed here.
        </Empty>
      ) : (
        <ul aria-label="Activity outside this platform" className="divide-y divide-line">
          {rows.map((row) => (
            <ActivityRow key={row.external_activity_id} row={row} />
          ))}
        </ul>
      )}
      <More query={query} />
    </Card>
  );
}

function ActivityRow({ row }: { row: Activity }) {
  const open = row.status === "OPEN";
  return (
    <li className="space-y-1.5 p-4 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={open ? "warning" : "neutral"}>{open ? "Open" : "Settled"}</Badge>
        <h3 className="font-semibold">{ACTIVITY[row.kind]}</h3>
        {row.instrument_id ? <InstrumentName id={row.instrument_id} /> : null}
        {row.simulated ? <SimulatedBadge /> : null}
      </div>
      <p className="break-words">{row.detail}</p>
      {row.resolution ? <SettledBy row={row} resolution={row.resolution} /> : null}
      <p className="text-xs text-fg-muted">
        Found <span className="num">{formatDateTime(row.detected_at)}</span>
        {row.resolved_at ? (
          <>
            , settled <span className="num">{formatDateTime(row.resolved_at)}</span>
          </>
        ) : null}
      </p>
    </li>
  );
}

/** How an item was settled, and by which statement, so that a person can see what was trusted over what. */
function SettledBy({ row, resolution }: { row: Activity; resolution: Schemas["ExternalActivityResolution"] }) {
  const by = row.resolved_by_statement_reconciliation_id;
  return (
    <p>
      {SETTLED[resolution]} {by ? <StatementNamed accountId={row.account_id} comparisonId={by} /> : null}
    </p>
  );
}

function StatementNamed({ accountId, comparisonId }: { accountId: string; comparisonId: string }) {
  const statement = useStatementComparison(accountId, comparisonId).data;
  if (!statement) return null;
  return (
    <>
      It was the statement as of <span className="num">{formatDateTime(statement.period_end)}</span>, compared{" "}
      <span className="num">{formatDateTime(statement.reconciled_at)}</span>.
    </>
  );
}

function ComparisonsCard({ accountId }: { accountId: string }) {
  const query = useStatementComparisons(accountId);
  const rows = query.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Card title="Comparisons" flush>
      {query.isPending ? (
        <Loading rows={3} label="Loading comparisons" />
      ) : query.isError ? (
        <Failure error={query.error} onRetry={() => void query.refetch()} what="comparisons" />
      ) : rows.length === 0 ? (
        <Empty title="No statement compared yet">Enter what your broker&apos;s statement says, and every difference from the books is listed here.</Empty>
      ) : (
        <ul aria-label="Comparisons" className="divide-y divide-line">
          {rows.map((row) => (
            <ComparisonRow key={row.statement_reconciliation_id} row={row} />
          ))}
        </ul>
      )}
      <More query={query} />
    </Card>
  );
}

/** "holdings and cash", or "trades, holdings and cash". Trades of no period are not named as compared. */
function sections(row: Comparison): string {
  const names = row.compared.filter((item) => item !== "TRADES" || row.period_start !== row.period_end).map((item) => SECTION[item]);
  return names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : (names[0] ?? "nothing");
}

function ComparisonRow({ row }: { row: Comparison }) {
  const agrees = row.status === "RECONCILED";
  return (
    <li className="space-y-2 p-4 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={agrees ? "positive" : "warning"}>{agrees ? "They agree" : `${row.breaks.length} ${row.breaks.length === 1 ? "difference" : "differences"}`}</Badge>
        <h3 className="font-semibold">
          As of <span className="num">{formatDateTime(row.period_end)}</span>
        </h3>
        <Badge>{row.origin === "SIMULATED" ? "Made-up statement" : "Entered by hand"}</Badge>
        {row.simulated ? <SimulatedBadge /> : null}
      </div>
      <p className="text-xs text-fg-muted">
        Compared {sections(row)} on <span className="num">{formatDateTime(row.reconciled_at)}</span>
        {row.statement_trades + row.ledger_trades > 0 ? `. ${row.matched_trades} of ${row.statement_trades} trades in the statement were found in the books` : ""}.
        {agrees ? " This does not make the books confirmed by the broker." : ""}
      </p>
      {row.breaks.length > 0 ? (
        <ul aria-label="Differences" className="space-y-2">
          {row.breaks.map((item, index) => (
            <li key={index} className="rounded-lg bg-muted px-3 py-2">
              <p className="flex flex-wrap items-center gap-2 font-medium">
                {DIFFERENCE[item.kind]}
                {item.instrument_id ? <InstrumentName id={item.instrument_id} /> : null}
              </p>
              <p className="break-words text-fg-muted">{item.detail}</p>
            </li>
          ))}
        </ul>
      ) : null}
    </li>
  );
}
