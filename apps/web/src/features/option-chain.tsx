"use client";

import type { Schemas } from "@aadhi/contracts";
import type { Route } from "next";
import Link from "next/link";
import { useState } from "react";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { SelectField } from "@/components/ui/field";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Failure, Loading } from "@/components/ui/states";
import { formatDateTime, formatDay, formatQuantity } from "@/lib/format";
import { useOptionChain } from "@/lib/queries";

type Row = Schemas["OptionChainRow"];
type Leg = Schemas["OptionLeg"];
type Side = "call" | "put";

const SIDE_NAME: Record<Side, string> = { call: "Calls", put: "Puts" };

const figure = (value: string | null | undefined) =>
  value === null || value === undefined ? <span className="text-fg-muted">—</span> : formatQuantity(value);

const FIGURES: ReadonlyArray<{ key: keyof Leg & string; header: string; help: string }> = [
  { key: "bid", header: "Bid", help: "What a buyer offers now." },
  { key: "ask", header: "Ask", help: "What a seller asks now." },
  { key: "last", header: "Last", help: "The newest price. It stays when the market is closed and nobody bids or asks." },
  { key: "delta", header: "Delta", help: "How much the option's price changes when the underlying rises by 1." },
  { key: "gamma", header: "Gamma", help: "How much delta changes when the underlying rises by 1." },
  { key: "theta", header: "Theta", help: "How much the price changes when one day passes and nothing else does. Usually a loss." },
  { key: "vega", header: "Vega", help: "How much the price changes when volatility rises by one percentage point." },
];

/** The options and the future on an instrument, for one expiry. Nothing is shown for an instrument without any. */
export function OptionChainCard({ instrument }: { instrument: Schemas["Instrument"] }) {
  const [expiry, setExpiry] = useState("");
  const [side, setSide] = useState<Side>("call");
  const chain = useOptionChain(instrument.instrument_id, expiry);
  const data = chain.data;

  // A refresh that fails leaves the figures of the last answer, with their time.
  if (chain.isError && !data) {
    return (
      <Card title="Futures and options">
        <Failure error={chain.error} onRetry={() => void chain.refetch()} what="futures and options" />
        {expiry ? (
          <Button size="sm" onClick={() => setExpiry("")}>
            Show the nearest expiry
          </Button>
        ) : null}
      </Card>
    );
  }
  if (!data || data.expiries.length === 0) return null;

  const rows = data.rows.filter((row) => row[side]);
  const columns: ReadonlyArray<Column<Row>> = [
    {
      key: "strike",
      header: "Strike",
      primary: true,
      cell: (row) => (
        <Link href={`/markets/${row[side]!.instrument_id}` as Route} className="num font-semibold text-accent-text hover:underline">
          {formatQuantity(row.strike)}
          {" "}
          <span className="sr-only">{side}</span>
        </Link>
      ),
    },
    ...FIGURES.map(({ key, header }) => ({ key, header, numeric: true, cell: (row: Row) => figure(row[side]?.[key]) })),
  ];

  return (
    <Card title="Futures and options" aside={data.simulated ? <SimulatedBadge /> : <Badge>Real prices</Badge>}>
      <div className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-2">
          <SelectField label="Expiry" value={expiry || (data.expiry ?? "").slice(0, 10)} onChange={(event) => setExpiry(event.target.value)}>
            {data.expiries.map((one) => (
              <option key={one.day} value={one.day}>
                {formatDay(one.day)}
              </option>
            ))}
          </SelectField>
          <SelectField
            label="Kind"
            hint={side === "call" ? "A call gains when the price rises." : "A put gains when the price falls."}
            value={side}
            onChange={(event) => setSide(event.target.value as Side)}
          >
            {(Object.keys(SIDE_NAME) as Side[]).map((value) => (
              <option key={value} value={value}>
                {SIDE_NAME[value]}
              </option>
            ))}
          </SelectField>
        </div>
        {chain.isPlaceholderData ? (
          <Loading label="Loading the prices of this expiry" />
        ) : (
          <>
            <p className="text-sm">
              {instrument.symbol} is at <span className="num font-medium">{data.underlying_price ? formatQuantity(data.underlying_price) : "no price"}</span>.
              {data.lot_size ? ` One lot is ${formatQuantity(data.lot_size)} units, and prices are for one unit.` : null}
              {data.as_of ? ` As of ${formatDateTime(data.as_of)}.` : null}
            </p>
            {chain.isError ? (
              <p role="status" className="text-sm text-warning">
                The newest prices could not be loaded. These are older.
              </p>
            ) : null}
            {data.future_instrument_id ? (
              <p className="flex flex-wrap items-center gap-3 text-sm">
                <span>
                  Future of the same expiry: <span className="num font-medium">{data.future_price ? formatQuantity(data.future_price) : "no price"}</span>
                </span>
                <Link href={`/markets/${data.future_instrument_id}` as Route} className={buttonClass("secondary", "sm")}>
                  Open the future
                </Link>
              </p>
            ) : null}
            <DataList caption={`${SIDE_NAME[side]} by strike`} columns={columns} rows={rows} rowKey={(row) => row.strike} />
          </>
        )}
        <details className="text-sm">
          <summary className="min-h-11 cursor-pointer font-medium text-accent-text sm:min-h-0">What the figures mean</summary>
          <dl className="mt-2 space-y-1.5">
            {FIGURES.map((one) => (
              <div key={one.key}>
                <dt className="inline font-medium">{one.header}: </dt>
                <dd className="inline text-fg-muted">{one.help}</dd>
              </div>
            ))}
          </dl>
        </details>
        <p className="text-xs text-fg-muted">
          These prices come from a formula with fixed inputs. They are not market prices and not a forecast.
          {data.volatility && data.interest_rate
            ? ` Inputs, as yearly fractions: volatility ${formatQuantity(data.volatility)}, interest ${formatQuantity(data.interest_rate)}. Both are assumptions.`
            : ""}{" "}
          A bought option can lose everything paid for it.
        </p>
        <SharingNotice text={data.sharing_notice} />
      </div>
    </Card>
  );
}
