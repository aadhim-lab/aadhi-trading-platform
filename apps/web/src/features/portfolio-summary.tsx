"use client";

import type { Schemas } from "@aadhi/contracts";
import { Info } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Stat } from "@/components/ui/card";
import { MoneyText, PnlText } from "@/components/ui/money";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { RECONCILIATION, SOURCE_CONFIDENCE } from "@/lib/copy";

type Portfolio = Schemas["Portfolio"];
type Absence = Schemas["Absence"];

/**
 * Why figures are missing, in words. The ledger names each missing figure as
 * `market_value:<instrument>` or `fx:<currency>` and gives the reason.
 */
export function absenceSentences(absences: readonly Absence[] | undefined): string[] {
  const unlicensed = new Set<string>();
  const unpriced = new Set<string>();
  const currencies = new Set<string>();
  for (const { field, reason } of absences ?? []) {
    if (field.startsWith("market_value:")) (reason === "NOT_LICENSED" ? unlicensed : unpriced).add(field);
    else if (field.startsWith("fx:")) currencies.add(field.slice(3));
  }
  const one = (count: number) => count === 1;
  const positions = (count: number) => (one(count) ? "1 position has" : `${count} positions have`);
  const out: string[] = [];
  if (unlicensed.size > 0) {
    out.push(
      `${positions(unlicensed.size)} no market value, because no licensed price is available for ${one(unlicensed.size) ? "it" : "them"}.`,
    );
  }
  if (unpriced.size > 0) out.push(`${positions(unpriced.size)} no price yet.`);
  if (currencies.size > 0) {
    out.push(`Amounts in ${[...currencies].sort().join(", ")} have no conversion rate yet, so they are not in the totals.`);
  }
  return out;
}

/** The part of the cash that belongs to trades which have not settled. The dates are not confirmed by a broker. */
function Unsettled({ rows }: { rows: ReadonlyArray<Schemas["CashSettlement"]> }) {
  return rows.map(({ currency, settled, unsettled }) => (
    <span key={currency} className="block">
      <MoneyText value={settled} /> settled,{" "}
      {unsettled.amount.startsWith("-") ? (
        <>
          <MoneyText value={{ ...unsettled, amount: unsettled.amount.slice(1) }} /> still to be paid
        </>
      ) : (
        <>
          <MoneyText value={unsettled} /> still to come in
        </>
      )}
    </span>
  ));
}

function CashStat({ data }: { data: Portfolio }) {
  if (data.cash_tracked === false) {
    return (
      <Stat label="Cash" hint="The cash balance at your broker is not known.">
        Not tracked
      </Stat>
    );
  }
  const unsettled = (data.cash_settlement ?? []).filter((row) => !/^-?0*\.?0*$/.test(row.unsettled.amount));
  return (
    <Stat label="Cash" hint={unsettled.length > 0 ? <Unsettled rows={unsettled} /> : undefined}>
      {data.cash.length === 0 ? (
        "None"
      ) : (
        <span className="flex flex-col">
          {data.cash.map((money) => (
            <MoneyText key={money.currency} value={money} />
          ))}
        </span>
      )}
    </Stat>
  );
}

/**
 * The headline figures of one account. When the ledger says the valuation is not complete,
 * no equity, market value or unrealised figure is shown: a total that leaves positions out
 * would read as the whole account.
 */
export function PortfolioSummary({ data }: { data: Portfolio }) {
  const complete = data.valuation_complete !== false;
  const reasons = absenceSentences(data.absences);
  // A total that leaves a currency out says so beside the figure, not only in the note below.
  const left = [...new Set((data.absences ?? []).filter((item) => item.field.startsWith("fx:")).map((item) => item.field.slice(3)))].sort();
  const without = left.length > 0 ? `Without anything in ${left.join(", ")}` : undefined;
  return (
    <>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-5 md:grid-cols-4">
        {complete ? (
          <>
            <Stat label="Equity">
              <MoneyText value={data.equity} />
            </Stat>
            <Stat label="Realised profit or loss">
              <PnlText value={data.realized_pnl} />
            </Stat>
            <Stat label="Unrealised profit or loss">
              <PnlText value={data.unrealized_pnl} />
            </Stat>
            <Stat label="Fees paid">
              <MoneyText value={data.fees_paid} />
            </Stat>
            <CashStat data={data} />
            <Stat label="Gross exposure">
              <MoneyText value={data.gross_exposure} />
            </Stat>
            <Stat label="Net exposure">
              <MoneyText value={data.net_exposure} />
            </Stat>
          </>
        ) : (
          <>
            {data.positions_cost ? (
              <Stat label="Cost of open positions" hint={without ?? "What they cost to buy, without fees."}>
                <MoneyText value={data.positions_cost} />
              </Stat>
            ) : null}
            <Stat label="Realised profit or loss" hint={without}>
              <PnlText value={data.realized_pnl} />
            </Stat>
            <Stat label="Fees recorded" hint={without}>
              <MoneyText value={data.fees_paid} />
            </Stat>
            <CashStat data={data} />
          </>
        )}
        {data.open_positions !== undefined ? <Stat label="Open positions" hint={without}>{data.open_positions}</Stat> : null}
      </dl>
      {complete ? null : (
        <div role="note" className="mt-4 flex gap-2 rounded-lg bg-muted p-3 text-sm">
          <Info aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-fg-muted" />
          <div>
            <p className="font-medium">Market value is not shown for this account.</p>
            {reasons.length > 0 ? (
              <ul className="mt-1 space-y-0.5 text-fg-muted">
                {reasons.map((reason) => (
                  <li key={reason}>{reason}</li>
                ))}
              </ul>
            ) : null}
          </div>
        </div>
      )}
      <SharingNotice text={data.sharing_notice} className="mt-4" />
      <p className="mt-4 flex flex-wrap gap-2 text-xs text-fg-muted">
        <Badge tone={data.reconciliation_status === "EXCEPTION" ? "warning" : "neutral"}>
          {RECONCILIATION[data.reconciliation_status]}
        </Badge>
        {data.source_confidence && data.source_confidence !== "SYNTHETIC" ? (
          <Badge tone={data.source_confidence === "USER_IMPORTED" ? "warning" : "neutral"}>
            {SOURCE_CONFIDENCE[data.source_confidence]}
          </Badge>
        ) : null}
        {data.cost_basis_method ? (
          <Badge>{data.cost_basis_method === "FIFO" ? "Oldest purchase sold first" : "Average cost"}</Badge>
        ) : null}
      </p>
    </>
  );
}
