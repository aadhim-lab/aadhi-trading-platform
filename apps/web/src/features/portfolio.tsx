"use client";

import type { Schemas } from "@aadhi/contracts";
import { Upload } from "lucide-react";
import type { Route } from "next";
import Link from "next/link";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Freshness, MoneyText, PnlText } from "@/components/ui/money";
import { More } from "@/components/ui/more";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { ACCOUNT_KIND, ENTRY_SOURCE, copy } from "@/lib/copy";
import { formatDateTime, formatQuantity } from "@/lib/format";
import { useLedgerEntries, useMe, usePortfolio, usePositions } from "@/lib/queries";
import { canTrade } from "@/lib/roles";
import { AdjustmentsCard } from "./adjustments";
import { FxRatesCard } from "./fx-rates";
import { InstrumentName } from "./instrument-name";
import { JournalCard } from "./journal";
import { PortfolioSummary } from "./portfolio-summary";
import { SettlementsCard } from "./settlements";
import { StatementsCard } from "./statements";

type Position = Schemas["Position"];
type LedgerEntry = Schemas["LedgerEntry"];

const NO_VALUE: Record<Schemas["AbsenceReason"], string> = {
  NOT_LICENSED: "No licensed price",
  NOT_YET_AVAILABLE: "No price yet",
  NOT_APPLICABLE: "Does not apply",
  NOT_PROVIDED: "Not provided",
  REDACTED: "Hidden",
  UNVERIFIABLE: "Cannot be checked",
};

const LEDGER_ACCOUNT: Record<string, string> = {
  cash: "Cash",
  broker: "Held at broker",
  position: "Position",
  realized_pnl: "Realised profit or loss",
  fees: "Fees",
  taxes: "Taxes",
  opening_equity: "Opening balance",
  income: "Dividends",
  suspense: "Cost waiting for the company's cash",
};

/** `cash:INR` reads "Cash INR". An instrument is named in its own column, so its ID is dropped. */
export function ledgerAccountName(account: string): string {
  const parts = account.split(":");
  const label = LEDGER_ACCOUNT[parts[0] ?? ""];
  const detail = parts.at(-1) ?? "";
  if (!label) return account;
  return /^[A-Z]{3,5}$/.test(detail) ? `${label} ${detail}` : label;
}

/** A figure the ledger left empty, with its reason in place of a number. Never a zero. */
function Missing({ position }: { position: Position }) {
  const reason = position.absences?.[0]?.reason;
  return <span className="text-fg-muted">{reason ? NO_VALUE[reason] : "—"}</span>;
}

/** The whole quantity, and the part of it that has not been delivered yet. */
function Held({ position }: { position: Position }) {
  const waiting = position.unsettled_quantity;
  return (
    <>
      {formatQuantity(position.quantity)}
      {waiting && !/^-?0*\.?0*$/.test(waiting) ? (
        <span className="block text-xs text-fg-muted">
          {waiting.startsWith("-") ? `${formatQuantity(waiting.slice(1))} still to be delivered out` : `${formatQuantity(waiting)} still to arrive`}
        </span>
      ) : null}
    </>
  );
}

export function PortfolioScreen() {
  const { account, isLoading, error, retry } = useAccount();
  const me = useMe();
  if (isLoading) return <Loading rows={6} label="Loading the account" />;
  if (error) return <Failure error={error} onRetry={retry} what="accounts" />;
  if (!account) {
    return (
      <>
        <PageHeader title={copy.portfolio} />
        <Card>
          <Empty
            title="You have no account yet"
            action={
              <Link href="/accounts" className={buttonClass("primary")}>
                Go to {copy.accounts}
              </Link>
            }
          >
            Create a paper account, or an imported account for your own trade history.
          </Empty>
        </Card>
      </>
    );
  }
  const imported = account.kind === "IMPORTED";
  return (
    <>
      <PageHeader
        title={copy.portfolio}
        actions={
          imported ? (
            <>
              <Link href={"/portfolio/checkup" as Route} className={buttonClass("secondary")}>
                {copy.checkup}
              </Link>
              <Link href="/import" className={buttonClass("primary")}>
                <Upload aria-hidden="true" className="size-4" />
                {copy.importTrades}
              </Link>
            </>
          ) : canTrade(me.data?.membership.roles ?? []) ? (
            <Link href={"/portfolio/rebalance" as Route} className={buttonClass("secondary")}>
              Rebalance
            </Link>
          ) : null
        }
      >
        <span>{account.name}</span>
        <Badge>{ACCOUNT_KIND[account.kind]}</Badge>
        {account.simulated ? <SimulatedBadge /> : null}
      </PageHeader>
      <div className="space-y-4">
        <SummaryCard accountId={account.account_id} />
        <FxRatesCard key={`rates-${account.account_id}`} accountId={account.account_id} />
        <PositionsCard accountId={account.account_id} imported={imported} />
        <SettlementsCard key={`settlements-${account.account_id}`} accountId={account.account_id} />
        <StatementsCard accountId={account.account_id} />
        <AdjustmentsCard key={`adjustments-${account.account_id}`} accountId={account.account_id} imported={imported} />
        <JournalCard key={account.account_id} accountId={account.account_id} />
        <LedgerCard accountId={account.account_id} />
      </div>
    </>
  );
}

function SummaryCard({ accountId }: { accountId: string }) {
  const portfolio = usePortfolio(accountId);
  const data = portfolio.data;
  return (
    <Card
      title="Summary"
      aside={
        data ? (
          <>
            {data.simulated ? <SimulatedBadge /> : null}
            <Freshness asOf={data.as_of} />
          </>
        ) : null
      }
    >
      {portfolio.isPending ? (
        <Loading rows={4} label="Loading the summary" />
      ) : portfolio.isError ? (
        <Failure error={portfolio.error} onRetry={() => void portfolio.refetch()} what="the summary" />
      ) : data ? (
        <PortfolioSummary data={data} />
      ) : null}
    </Card>
  );
}

function PositionsCard({ accountId, imported }: { accountId: string; imported: boolean }) {
  const positions = usePositions(accountId);
  const rows = positions.data?.pages.flatMap((page) => page.items) ?? [];
  const columns: ReadonlyArray<Column<Position>> = [
    {
      key: "instrument",
      header: "Instrument",
      primary: true,
      cell: (position) => (
        <span className="flex flex-wrap items-center gap-2">
          <Link href={`/markets/${position.instrument_id}`} className="text-accent-text hover:underline">
            <InstrumentName id={position.instrument_id} />
          </Link>
          {position.simulated ? <SimulatedBadge /> : null}
          {position.notes?.includes("SOLD_MORE_THAN_BOUGHT") ? (
            <Badge tone="warning" title="Your files show more sold than bought, so earlier purchases are probably missing.">
              More sold than bought
            </Badge>
          ) : null}
          <SharingNotice text={position.sharing_notice} className="w-full" />
        </span>
      ),
    },
    { key: "quantity", header: "Quantity", numeric: true, cell: (position) => <Held position={position} /> },
    { key: "average", header: "Average cost", numeric: true, cell: (position) => <MoneyText value={position.average_cost} /> },
    {
      key: "cost",
      header: "Cost",
      numeric: true,
      cell: (position) => (position.cost_basis ? <MoneyText value={position.cost_basis} /> : <span className="text-fg-muted">—</span>),
    },
    {
      key: "price",
      header: "Price",
      numeric: true,
      cell: (position) =>
        position.market_price ? (
          <span className="inline-flex flex-wrap items-center justify-end gap-1">
            <MoneyText value={position.market_price} />
            {position.price_stale ? <Badge tone="warning">Out of date</Badge> : null}
          </span>
        ) : (
          <Missing position={position} />
        ),
    },
    {
      key: "value",
      header: "Market value",
      numeric: true,
      cell: (position) => (position.market_value ? <MoneyText value={position.market_value} /> : <Missing position={position} />),
    },
    {
      key: "unrealised",
      header: "Unrealised",
      numeric: true,
      cell: (position) => (position.unrealized_pnl ? <PnlText value={position.unrealized_pnl} /> : <Missing position={position} />),
    },
    { key: "realised", header: "Realised", numeric: true, cell: (position) => <PnlText value={position.realized_pnl} /> },
  ];
  return (
    <Card title="Positions" flush>
      {positions.isPending ? (
        <Loading rows={5} label="Loading positions" />
      ) : positions.isError ? (
        <Failure error={positions.error} onRetry={() => void positions.refetch()} what="positions" />
      ) : rows.length === 0 ? (
        <Empty title="No open position">
          {imported ? "Import a tradebook to see what the account holds." : "Positions appear here when an order is filled."}
        </Empty>
      ) : (
        <DataList
          caption="Positions"
          columns={columns}
          rows={rows}
          rowKey={(position) => position.instrument_id}
        />
      )}
      <More query={positions} />
    </Card>
  );
}

function LedgerCard({ accountId }: { accountId: string }) {
  const ledger = useLedgerEntries(accountId);
  const rows = ledger.data?.pages.flatMap((page) => page.items) ?? [];
  const columns: ReadonlyArray<Column<LedgerEntry>> = [
    {
      key: "when",
      header: "When",
      primary: true,
      cell: (entry) => <span className="num">{formatDateTime(entry.effective_at ?? entry.posted_at)}</span>,
    },
    {
      key: "what",
      header: "What",
      cell: (entry) => (
        <span className="flex flex-wrap items-center gap-2">
          {ENTRY_SOURCE[entry.source_type]}
          {entry.reverses_entry_id ? <Badge tone="warning">Reversal</Badge> : null}
          {entry.simulated ? <SimulatedBadge /> : null}
          <SharingNotice text={entry.sharing_notice} className="w-full" />
        </span>
      ),
    },
    {
      key: "instrument",
      header: "Instrument",
      cell: (entry) => (entry.instrument_id ? <InstrumentName id={entry.instrument_id} /> : <span className="text-fg-muted">—</span>),
    },
    { key: "account", header: "Ledger account", cell: (entry) => <span title={entry.ledger_account}>{ledgerAccountName(entry.ledger_account)}</span> },
    {
      key: "debit",
      header: "Debit",
      numeric: true,
      cell: (entry) => (entry.direction === "DEBIT" ? <MoneyText value={entry.amount} /> : null),
    },
    {
      key: "credit",
      header: "Credit",
      numeric: true,
      cell: (entry) => (entry.direction === "CREDIT" ? <MoneyText value={entry.amount} /> : null),
    },
  ];
  return (
    <Card title="Ledger" flush>
      {ledger.isPending ? (
        <Loading rows={5} label="Loading the ledger" />
      ) : ledger.isError ? (
        <Failure error={ledger.error} onRetry={() => void ledger.refetch()} what="the ledger" />
      ) : rows.length === 0 ? (
        <Empty title="No ledger entry yet" />
      ) : (
        <DataList caption="Ledger entries" columns={columns} rows={rows} rowKey={(entry) => entry.entry_id} />
      )}
      <More query={ledger} />
    </Card>
  );
}
