"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField, TextField } from "@/components/ui/field";
import { FormError } from "@/components/ui/states";

type Field = Schemas["ImportField"];
type Mapping = Schemas["ImportMapping"];
type Columns = Schemas["ImportFileColumns"];

const FIELDS: ReadonlyArray<{ field: Field; label: string; hint?: string }> = [
  { field: "SYMBOL", label: "Symbol or name" },
  { field: "SIDE", label: "Buy or sell" },
  { field: "QUANTITY", label: "Quantity" },
  { field: "PRICE", label: "Price of one, in rupees" },
  { field: "EXECUTED_AT", label: "Date and time in one column" },
  { field: "TRADE_DATE", label: "Date" },
  { field: "TRADE_TIME", label: "Time" },
  { field: "EXCHANGE", label: "Exchange" },
  { field: "ISIN", label: "ISIN", hint: "The 12-character number of a share, such as INE002A01018. It finds the share even if the name differs." },
  { field: "TRADE_ID", label: "Trade number", hint: "Different for every trade. It finds a trade again in another file." },
  { field: "ORDER_ID", label: "Order number" },
  { field: "STATUS", label: "Status", hint: "In a list of orders. Cancelled and rejected ones are then left out." },
];

const ISIN = /^[A-Z]{2}[A-Z0-9]{9}[0-9]$/;

/** Asks which column of a trade file is which. The service suggests; the person decides. */
export function ColumnsForm({
  read,
  initial,
  onSubmit,
  onBack,
  busy,
  error,
}: {
  read: Columns;
  initial?: Mapping | undefined;
  onSubmit: (mapping: Mapping) => void;
  onBack: () => void;
  busy: boolean;
  error: Error | null;
}) {
  const [broker, setBroker] = useState(initial?.broker ?? "");
  const [chosen, setChosen] = useState<Partial<Record<Field, number>>>(() =>
    Object.fromEntries((initial?.columns ?? read.suggested).map((choice) => [choice.field, choice.column])),
  );
  const [exchange, setExchange] = useState(initial?.exchange ?? "");
  const [order, setOrder] = useState<Schemas["ImportDateOrder"] | "">(initial?.date_order ?? read.date_order ?? "");
  const [zone, setZone] = useState(initial?.time_zone ?? read.time_zone ?? "Asia/Kolkata");

  const columnOf = (field: Field) => read.columns.find((column) => column.column === chosen[field]);
  const used = Object.values(chosen).filter((column) => column !== undefined);
  const missing = [
    ...(broker.trim() ? [] : ["the broker"]),
    ...(["SYMBOL", "SIDE", "QUANTITY", "PRICE"] as const)
      .filter((field) => !chosen[field])
      .map((field) => FIELDS.find((item) => item.field === field)!.label.toLowerCase()),
    ...(chosen.EXECUTED_AT || chosen.TRADE_DATE ? [] : ["the date"]),
    ...(chosen.EXCHANGE || exchange.trim() ? [] : ["the exchange"]),
    ...(read.date_order_unclear && !order ? ["how the dates are written"] : []),
  ];
  const twice = new Set(used).size !== used.length;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (missing.length > 0 || twice) return;
    onSubmit({
      broker: broker.trim(),
      header_row: read.header_row,
      columns: FIELDS.flatMap(({ field }) => {
        const column = columnOf(field);
        return column ? [{ field, column: column.column, name: column.name }] : [];
      }),
      exchange: chosen.EXCHANGE ? null : exchange.trim(),
      date_order: order || null,
      time_zone: zone,
      ...(initial?.isins ? { isins: initial.isins } : {}),
    });
  }

  const sample = columnOf(chosen.EXECUTED_AT ? "EXECUTED_AT" : "TRADE_DATE")?.samples[0];
  return (
    <Card title="Which column is which?" className="max-w-3xl">
      <form onSubmit={submit} className="space-y-4" noValidate>
        <p className="text-sm text-fg-muted">
          The headings were found in row {read.header_row}, with {read.rows_total} rows below. What could be told from them is filled in.
          Check it and choose the rest.
        </p>
        <TextField
          label="Name of the broker"
          hint="Shown with the import."
          required
          maxLength={40}
          autoComplete="off"
          value={broker}
          onChange={(event) => setBroker(event.target.value)}
        />
        <div className="grid gap-4 sm:grid-cols-2">
          {FIELDS.map(({ field, label, hint }) => (
            <SelectField
              key={field}
              label={label}
              hint={columnOf(field) ? `In the file: ${columnOf(field)!.samples.join(", ") || "nothing"}` : hint}
              value={chosen[field] ?? ""}
              onChange={(event) => setChosen({ ...chosen, [field]: event.target.value ? Number(event.target.value) : undefined })}
            >
              <option value="">Not in the file</option>
              {read.columns.map((column) => (
                <option key={column.column} value={column.column}>
                  {column.name || `Column ${column.column}`}
                </option>
              ))}
            </SelectField>
          ))}
          {chosen.EXCHANGE ? null : (
            <TextField
              label="Exchange of every trade"
              hint="For example NSE or BSE."
              maxLength={16}
              autoComplete="off"
              value={exchange}
              onChange={(event) => setExchange(event.target.value.toUpperCase())}
            />
          )}
          <SelectField
            label="How dates are written"
            hint={sample ? `In the file: ${sample}` : undefined}
            value={order}
            onChange={(event) => setOrder(event.target.value as typeof order)}
          >
            <option value="">{read.date_order_unclear ? "Choose" : "Clear from the file"}</option>
            <option value="DAY_FIRST">Day first, 31/12/2026</option>
            <option value="MONTH_FIRST">Month first, 12/31/2026</option>
            <option value="YEAR_FIRST">Year first, 26-12-31</option>
          </SelectField>
          <SelectField label="Times are in" value={zone} onChange={(event) => setZone(event.target.value)}>
            <option value="Asia/Kolkata">Indian time</option>
            <option value="UTC">UTC</option>
          </SelectField>
        </div>
        {missing.length > 0 ? <p className="text-sm text-fg-muted">Still needed: {missing.join(", ")}.</p> : null}
        {twice ? (
          <p role="alert" className="text-sm text-negative">
            One column is chosen for two things.
          </p>
        ) : null}
        <FormError error={error} />
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button onClick={onBack}>Choose another file</Button>
          <Button type="submit" variant="primary" busy={busy} disabled={missing.length > 0 || twice}>
            Read the trades
          </Button>
        </div>
      </form>
    </Card>
  );
}

/** Asks for the ISIN of symbols that match no instrument, then has the file read again. */
export function IsinForm({
  symbols,
  onSubmit,
  busy,
  error,
}: {
  symbols: readonly string[];
  onSubmit: (isins: Record<string, string>) => void;
  busy: boolean;
  error: Error | null;
}) {
  const [typed, setTyped] = useState<Record<string, string>>({});
  const entries = Object.entries(typed).filter(([, isin]) => isin !== "");
  const wrong = (isin: string | undefined) => (isin && !ISIN.test(isin) ? "An ISIN has 12 characters, such as INE002A01018." : undefined);
  return (
    <Card title="Not recognised">
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          onSubmit(Object.fromEntries(entries));
        }}
      >
        <p className="text-sm text-fg-muted">
          These names match no instrument. Give the ISIN of a share to include its trades. Your broker shows it with your
          holdings. Leave a field empty to leave those trades out.
        </p>
        <div className="grid gap-4 sm:grid-cols-2">
          {symbols.slice(0, 20).map((symbol) => (
            <TextField
              key={symbol}
              label={`ISIN of ${symbol}`}
              maxLength={12}
              autoComplete="off"
              error={wrong(typed[symbol])}
              value={typed[symbol] ?? ""}
              onChange={(event) => setTyped({ ...typed, [symbol]: event.target.value.trim().toUpperCase() })}
            />
          ))}
        </div>
        {symbols.length > 20 ? <p className="text-sm text-fg-muted">And {symbols.length - 20} more. They follow once these are done.</p> : null}
        <FormError error={error} />
        <div className="flex justify-end">
          <Button type="submit" busy={busy} disabled={entries.length === 0 || entries.some(([, isin]) => wrong(isin))}>
            Read the file again
          </Button>
        </div>
      </form>
    </Card>
  );
}
