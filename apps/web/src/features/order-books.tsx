"use client";

import type { Schemas } from "@aadhi/contracts";
import { Badge } from "@/components/ui/badge";
import { Failure } from "@/components/ui/states";
import { BOOK_CHECK } from "@/lib/copy";
import { formatDateTime, formatFact } from "@/lib/format";
import { useOrderReconciliation } from "@/lib/queries";

/** Whether the ledger's own books agree with a finished order: its fills, the position and the cash. */
export function OrderBooks({ order }: { order: Schemas["Order"] }) {
  const query = useOrderReconciliation(order.account_id, order.order_id);
  const result = query.data;
  if (query.isPending) return null;
  // An order that never traded may have nothing to compare, so only a filled one is said to wait.
  if (!query.isError && !result && order.state !== "FILLED") return null;
  return (
    <section aria-label="Check against the books" className="space-y-2 border-t border-line pt-3 text-sm">
      <h3 className="flex flex-wrap items-center gap-2 font-semibold">
        Check against the books
        {result ? <Badge tone={result.status === "RECONCILED" ? "positive" : "warning"}>{result.status === "RECONCILED" ? "They agree" : "A difference was found"}</Badge> : null}
      </h3>
      {query.isError ? (
        <Failure error={query.error} onRetry={() => void query.refetch()} what="the check against the books" />
      ) : result ? (
        <>
          <ul className="space-y-1.5">
            {result.checks.map((check) => (
              <li key={check.name}>
                <p className="flex flex-wrap justify-between gap-x-3">
                  <span>{BOOK_CHECK[check.name]}</span>
                  <span className="font-medium">{check.agrees ? "Agrees" : "Differs"}</span>
                </p>
                {check.agrees ? null : (
                  <p className="text-xs text-warning">
                    Expected <span className="num">{formatFact(check.expected)}</span>, found <span className="num">{formatFact(check.found)}</span>.
                    {check.detail ? ` ${check.detail}` : ""}
                  </p>
                )}
              </li>
            ))}
          </ul>
          <p className="text-xs text-fg-muted">
            {result.status === "RECONCILED" ? "" : "Nothing was changed to make them agree. "}Compared <span className="num">{formatDateTime(result.reconciled_at)}</span>
          </p>
        </>
      ) : (
        <p className="text-fg-muted">The ledger has not compared this order yet.</p>
      )}
    </section>
  );
}
