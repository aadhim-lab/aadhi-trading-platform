"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState } from "react";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { SelectField } from "@/components/ui/field";
import { MoneyText } from "@/components/ui/money";
import { More } from "@/components/ui/more";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { SIDE } from "@/lib/copy";
import { formatDay, formatQuantity } from "@/lib/format";
import { useSettlements } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";

type Settlement = Schemas["Settlement"];

const COLUMNS: ReadonlyArray<Column<Settlement>> = [
  {
    key: "instrument",
    header: "Trade",
    primary: true,
    cell: (row) => (
      <span className="flex flex-wrap items-center gap-2">
        <span>
          {SIDE[row.side]} <span className="num">{formatQuantity(row.quantity)}</span>
        </span>
        <InstrumentName id={row.instrument_id} />
        {row.simulated ? <SimulatedBadge /> : null}
        <SharingNotice text={row.sharing_notice} className="w-full" />
      </span>
    ),
  },
  { key: "traded", header: "Traded", cell: (row) => <span className="num">{formatDay(row.trade_date)}</span> },
  {
    key: "settles",
    header: "Settles",
    cell: (row) =>
      row.settlement_date ? (
        <span className="flex flex-wrap items-center gap-2">
          <span className="num">{formatDay(row.settlement_date)}</span>
          {row.cycle ? <span className="num text-xs text-fg-muted">{row.cycle}</span> : null}
          {row.basis ? <Badge tone={row.basis === "ASSUMED" ? "warning" : "neutral"}>{row.basis === "ASSUMED" ? "Assumed" : "Market rule"}</Badge> : null}
        </span>
      ) : (
        <span className="text-fg-muted">Date not kept</span>
      ),
  },
  {
    key: "cash",
    header: "Cash",
    numeric: true,
    cell: (row) => (row.cash ? <MoneyText value={row.cash} /> : <span className="text-fg-muted">Not tracked</span>),
  },
  {
    key: "status",
    header: "Status",
    cell: (row) => <Badge tone={row.status === "PENDING" ? "accent" : "neutral"}>{row.status === "PENDING" ? "Not settled yet" : "Settled"}</Badge>,
  },
];

/** When each trade settles. The dates come from a cycle, not from a broker, and the card says so. */
export function SettlementsCard({ accountId }: { accountId: string }) {
  const [status, setStatus] = useState<Settlement["status"] | "">("");
  const query = useSettlements(accountId, status);
  const rows = query.data?.pages.flatMap((page) => page.items) ?? [];
  // An account that never traded has nothing to settle, so the card stays away.
  if (status === "" && !query.isError && rows.length === 0) return null;
  return (
    <Card title="When trades settle" flush>
      <div className="space-y-3 border-b border-line p-4">
        <p className="text-sm text-fg-muted">
          No broker has confirmed these dates. “Market rule” is the published cycle of the market; “Assumed” is this platform&apos;s own choice.
          {rows.some((row) => !row.holidays_considered) ? " Exchange holidays are not known here, so a date can be too early." : ""}
        </p>
        <div className="sm:max-w-xs">
          <SelectField label="Show trades" value={status} onChange={(event) => setStatus(event.target.value as Settlement["status"] | "")}>
            <option value="">All</option>
            <option value="PENDING">Not settled yet</option>
            <option value="SETTLED">Settled</option>
          </SelectField>
        </div>
      </div>
      {query.isPending ? (
        <Loading rows={3} label="Loading settlement dates" />
      ) : query.isError ? (
        <Failure error={query.error} onRetry={() => void query.refetch()} what="settlement dates" />
      ) : rows.length === 0 ? (
        <Empty title="No trades here" />
      ) : (
        <DataList caption="Settlement dates" columns={COLUMNS} rows={rows} rowKey={(row) => row.trade_id} />
      )}
      <More query={query} />
    </Card>
  );
}
