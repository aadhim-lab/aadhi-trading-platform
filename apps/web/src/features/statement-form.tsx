"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { CheckboxField, SelectField, TextField } from "@/components/ui/field";
import { FormError } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { SIDE } from "@/lib/copy";
import { formatDateTime, formatQuantity, fromLocalInput, isPositiveDecimal, plainDecimal, toLocalInput } from "@/lib/format";
import { useCompareStatement, useInstrument, usePortfolio } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";
import { InstrumentPicker } from "./order-ticket";

type Trade = Schemas["StatementTrade"];
type Holding = Schemas["StatementPosition"];

const SIGNED = /^-?\d+(\.\d+)?$/;

/**
 * What a person reads off a statement, entered by hand. Nothing is filled in from the books:
 * a statement that repeats the books proves nothing.
 *
 * Trades are asked for only on an imported account. The simulated venue hands out no statement,
 * and a trade typed there could never be booked, which would keep the account blocked.
 */
export function StatementForm({ account, onDone }: { account: Schemas["Account"]; onDone: () => void }) {
  const imported = account.kind === "IMPORTED";
  const portfolio = usePortfolio(account.account_id).data;
  const cashCurrencies = portfolio && portfolio.cash_tracked !== false ? [...new Set([account.base_currency, ...portfolio.cash.map((money) => money.currency)])] : [];
  const [asOf, setAsOf] = useState(() => toLocalInput(new Date()));
  const [withHoldings, setWithHoldings] = useState(false);
  const [holdings, setHoldings] = useState<Holding[]>([]);
  const [withCash, setWithCash] = useState(false);
  const [cash, setCash] = useState<Record<string, string>>({});
  const [withTrades, setWithTrades] = useState(false);
  const [from, setFrom] = useState("");
  const [trades, setTrades] = useState<Trade[]>([]);
  const compare = useCompareStatement(account.account_id);
  const { keyFor } = useIdempotencyKey();

  const end = fromLocalInput(asOf);
  const start = withTrades ? fromLocalInput(from) : end;
  const amounts = cashCurrencies.map((currency) => ({ currency, amount: plainDecimal(cash[currency] ?? "") }));
  const backwards = start !== null && end !== null && Date.parse(start) > Date.parse(end);
  const ready =
    start !== null && end !== null && !backwards && (withHoldings || withCash || withTrades) && (!withCash || amounts.every((money) => SIGNED.test(money.amount)));

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    const body: Schemas["VenueStatement"] = {
      // The same name each time: a difference is settled only by a statement from the same place.
      venue: imported ? (account.broker ?? "BROKER").toUpperCase().slice(0, 32) : "PAPER",
      origin: imported ? "USER_PROVIDED" : "SIMULATED",
      period_start: start,
      period_end: end,
      trades: withTrades ? trades : [],
      ...(withHoldings ? { positions: holdings } : {}),
      ...(withCash ? { cash: amounts } : {}),
    };
    compare.mutate({ body, key: keyFor(body) }, { onSuccess: onDone });
  }

  return (
    <Card title="Compare a statement">
      <form onSubmit={submit} noValidate className="space-y-5 text-sm">
        <p className="text-fg-muted">
          Enter exactly what the statement says, also where you expect a difference. Every difference is listed and nothing in the books is
          changed.{" "}
          {imported
            ? ""
            : "This account is simulated, so its statement is too. If it does not match, new orders that add exposure are refused here until a newer statement agrees."}
        </p>
        <div className="sm:max-w-xs">
          <TextField
            label="Statement as of"
            type="datetime-local"
            step={1}
            hint="The time its holdings and cash are for. Not in the future."
            value={asOf}
            onChange={(event) => setAsOf(event.target.value)}
          />
        </div>

        <CheckboxField label="It lists what is held" checked={withHoldings} onChange={(event) => setWithHoldings(event.target.checked)} />
        {withHoldings ? (
          <Section label="Holdings in the statement" empty="Nothing held. Add each holding, or leave this empty if the statement shows none.">
            {holdings.map((row) => (
              <Entry key={row.instrument_id} label={`holding of ${row.quantity}`} onRemove={() => setHoldings(holdings.filter((item) => item !== row))}>
                <InstrumentName id={row.instrument_id} /> <span className="num">{formatQuantity(row.quantity)}</span>
              </Entry>
            ))}
            <AddHolding onAdd={(row) => setHoldings([...holdings.filter((item) => item.instrument_id !== row.instrument_id), row])} />
          </Section>
        ) : null}

        {cashCurrencies.length > 0 ? (
          <CheckboxField label="It shows the cash balance" checked={withCash} onChange={(event) => setWithCash(event.target.checked)} />
        ) : (
          <p className="text-fg-muted">Cash is not compared: the balance at your broker is not kept here.</p>
        )}
        {withCash ? (
          <div className="grid gap-3 sm:max-w-xl sm:grid-cols-2">
            {cashCurrencies.map((currency) => {
              const text = cash[currency] ?? "";
              return (
                <TextField
                  key={currency}
                  label={`Cash (${currency})`}
                  inputMode="decimal"
                  value={text}
                  error={text && !SIGNED.test(plainDecimal(text)) ? "Enter a number." : undefined}
                  onChange={(event) => setCash({ ...cash, [currency]: event.target.value })}
                />
              );
            })}
          </div>
        ) : null}

        {imported ? (
          <CheckboxField
            label="It lists trades"
            hint="Every trade of the period must be entered. One that is left out counts as a difference."
            checked={withTrades}
            onChange={(event) => setWithTrades(event.target.checked)}
          />
        ) : null}
        {withTrades ? (
          <>
            <div className="sm:max-w-xs">
              <TextField
                label="Trades from"
                type="datetime-local"
                step={1}
                value={from}
                error={backwards ? "This is after the date of the statement." : undefined}
                onChange={(event) => setFrom(event.target.value)}
              />
            </div>
            <Section label="Trades in the statement" empty="No trade entered.">
              {trades.map((row) => (
                <Entry key={row.venue_execution_id} label={`trade ${row.venue_execution_id}`} onRemove={() => setTrades(trades.filter((item) => item !== row))}>
                  {SIDE[row.side]} <span className="num">{formatQuantity(row.quantity)}</span> <InstrumentName id={row.instrument_id} /> at{" "}
                  <span className="num">
                    {formatQuantity(row.price.amount)} {row.price.currency}, {formatDateTime(row.executed_at)}
                  </span>
                  , trade ID {row.venue_execution_id}
                </Entry>
              ))}
              <AddTrade taken={trades.map((row) => row.venue_execution_id)} onAdd={(row) => setTrades([...trades, row])} />
            </Section>
          </>
        ) : null}

        <FormError error={compare.error} />
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button onClick={onDone}>Cancel</Button>
          <Button type="submit" variant="primary" busy={compare.isPending} disabled={!ready}>
            Compare
          </Button>
        </div>
      </form>
    </Card>
  );
}

function Section({ label, empty, children }: { label: string; empty: string; children: [ReactNode[], ReactNode] }) {
  const [rows, add] = children;
  return (
    <section aria-label={label} className="space-y-3 rounded-lg border border-line p-3">
      {rows.length === 0 ? <p className="text-fg-muted">{empty}</p> : <ul className="divide-y divide-line">{rows}</ul>}
      {add}
    </section>
  );
}

function Entry({ label, onRemove, children }: { label: string; onRemove: () => void; children: ReactNode }) {
  return (
    <li className="flex items-center justify-between gap-3 py-2 first:pt-0">
      <span className="min-w-0 break-words">{children}</span>
      <Button size="sm" variant="ghost" aria-label={`Remove ${label}`} onClick={onRemove}>
        Remove
      </Button>
    </li>
  );
}

function Chosen({ id, onClear }: { id: string; onClear: () => void }) {
  return (
    <p className="flex flex-wrap items-center justify-between gap-2">
      <InstrumentName id={id} />
      <Button size="sm" variant="ghost" onClick={onClear}>
        Choose another
      </Button>
    </p>
  );
}

function AddHolding({ onAdd }: { onAdd: (row: Holding) => void }) {
  const [instrument, setInstrument] = useState<string | null>(null);
  const [quantity, setQuantity] = useState("");
  const value = plainDecimal(quantity);
  if (!instrument) return <InstrumentPicker onPick={setInstrument} />;
  return (
    <div className="space-y-3">
      <Chosen id={instrument} onClear={() => setInstrument(null)} />
      <TextField label="Quantity held" hint="Put a minus sign before a short position." inputMode="decimal" value={quantity} onChange={(event) => setQuantity(event.target.value)} />
      <Button
        disabled={!SIGNED.test(value)}
        onClick={() => {
          onAdd({ instrument_id: instrument, quantity: value });
          setInstrument(null);
          setQuantity("");
        }}
      >
        Add holding
      </Button>
    </div>
  );
}

function AddTrade({ taken, onAdd }: { taken: string[]; onAdd: (row: Trade) => void }) {
  const [instrument, setInstrument] = useState<string | null>(null);
  const currency = useInstrument(instrument ?? "").data?.quote_currency;
  const [id, setId] = useState("");
  const [side, setSide] = useState<Schemas["Side"]>("BUY");
  const [quantity, setQuantity] = useState("");
  const [price, setPrice] = useState("");
  const [at, setAt] = useState("");
  if (!instrument) return <InstrumentPicker onPick={setInstrument} />;
  const executed = fromLocalInput(at);
  const repeated = taken.includes(id.trim());
  const ready = id.trim() !== "" && !repeated && isPositiveDecimal(plainDecimal(quantity)) && isPositiveDecimal(plainDecimal(price)) && executed !== null && currency !== undefined;
  return (
    <div className="space-y-3">
      <Chosen id={instrument} onClear={() => setInstrument(null)} />
      <div className="grid gap-3 sm:grid-cols-2">
        <TextField label="Trade ID" hint="As the statement prints it." maxLength={128} value={id} error={repeated ? "This trade is already entered." : undefined} onChange={(event) => setId(event.target.value)} />
        <SelectField label="Bought or sold" value={side} onChange={(event) => setSide(event.target.value as Schemas["Side"])}>
          <option value="BUY">Bought</option>
          <option value="SELL">Sold</option>
        </SelectField>
        <TextField label="Quantity" inputMode="decimal" value={quantity} onChange={(event) => setQuantity(event.target.value)} />
        <TextField label={currency ? `Price (${currency})` : "Price"} inputMode="decimal" value={price} onChange={(event) => setPrice(event.target.value)} />
        <TextField label="Traded at" type="datetime-local" step={1} value={at} onChange={(event) => setAt(event.target.value)} />
      </div>
      <Button
        disabled={!ready}
        onClick={() => {
          if (!ready) return;
          onAdd({
            venue_execution_id: id.trim(),
            instrument_id: instrument,
            side,
            quantity: plainDecimal(quantity),
            price: { amount: plainDecimal(price), currency },
            executed_at: executed,
          });
          setInstrument(null);
          setId("");
          setQuantity("");
          setPrice("");
        }}
      >
        Add trade
      </Button>
    </div>
  );
}
