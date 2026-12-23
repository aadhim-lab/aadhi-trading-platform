"use client";

import { useState } from "react";
import { Card } from "@/components/ui/card";
import { DataList } from "@/components/ui/data-list";
import { Failure, Loading } from "@/components/ui/states";
import { USAGE_METER } from "@/lib/copy";
import { formatDay, formatQuantity } from "@/lib/format";
import { useUsage } from "@/lib/queries";

const DAYS = 30;

function dayBefore(days: number): string {
  return new Date(Date.now() - days * 86_400_000).toISOString().slice(0, 10);
}

/** What the workspace used in the last 30 days. Counts only: nothing here is a price or a bill. */
export function UsageCard() {
  const [period] = useState(() => ({ from: dayBefore(DAYS - 1), to: dayBefore(0) }));
  const usage = useUsage(period);
  return (
    <Card title={`Use in the last ${DAYS} days`}>
      {usage.isPending ? (
        <Loading rows={3} label="Loading use" />
      ) : usage.isError ? (
        <Failure error={usage.error} onRetry={() => void usage.refetch()} what="use" />
      ) : (
        <>
          <dl className="space-y-2 text-sm">
            {usage.data.totals.map((total) => (
              <div key={total.meter} className="flex justify-between gap-4">
                <dt className="text-fg-muted">{USAGE_METER[total.meter]}</dt>
                <dd className="num font-medium">{formatQuantity(String(total.quantity))}</dd>
              </div>
            ))}
          </dl>
          {usage.data.days.length > 0 ? (
            <details className="mt-3">
              <summary className="flex min-h-11 cursor-pointer items-center text-sm font-medium text-accent-text sm:min-h-6">Day by day</summary>
              <DataList
                caption="Use by day"
                rows={usage.data.days.toReversed()}
                rowKey={(row) => `${row.day}-${row.meter}`}
                columns={[
                  { key: "day", header: "Day (UTC)", primary: true, cell: (row) => <span className="num">{formatDay(row.day)}</span> },
                  { key: "meter", header: "What", cell: (row) => USAGE_METER[row.meter] },
                  { key: "quantity", header: "Count", numeric: true, cell: (row) => formatQuantity(String(row.quantity)) },
                ]}
              />
            </details>
          ) : null}
          <p className="mt-3 text-xs text-fg-muted">Counts for the whole workspace. Nothing is charged for them.</p>
        </>
      )}
    </Card>
  );
}
