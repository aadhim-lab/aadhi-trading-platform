"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField, TextField } from "@/components/ui/field";
import { FormError } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { brand } from "@/lib/brand";
import { isPositiveDecimal, plainDecimal } from "@/lib/format";
import { useCreateTradingViewSource, useInstrument } from "@/lib/queries";
import { InstrumentPicker } from "./order-ticket";
import { StepUpPrompt, needsStepUp } from "./step-up";
import { versionInForce } from "./version-approval";

const SYMBOL = /^[A-Za-z0-9_]{1,40}:[A-Za-z0-9_.&!/+-]{1,80}$/;

/** What decides the side: the person, or a strategy of theirs in Pine Script. */
const SIDES = { buy: "buy", strategy: "{{strategy.order.action}}" } as const;

/** The text of an alert. TradingView fills in what is in double braces. */
export function alertMessage(side: keyof typeof SIDES, quantity: string): string {
  return JSON.stringify({ exchange: "{{exchange}}", ticker: "{{ticker}}", side: SIDES[side], quantity, sent_at: "{{timenow}}" }, null, 2);
}

interface Picked {
  id: string;
  symbol: string;
}

export function AddTradingViewForm({ account, strategies, onDone }: { account: Schemas["Account"]; strategies: readonly Schemas["Strategy"][]; onDone: () => void }) {
  const [name, setName] = useState("TradingView");
  const [strategyId, setStrategyId] = useState(strategies[0]!.strategy_id);
  const [picked, setPicked] = useState<readonly Picked[]>([]);
  const [quantity, setQuantity] = useState("");
  const [checked, setChecked] = useState(false);
  const create = useCreateTradingViewSource();
  const { keyFor, reset } = useIdempotencyKey();
  const strategy = strategies.find((item) => item.strategy_id === strategyId) ?? strategies[0]!;
  const version = versionInForce(strategy) ?? strategy.versions[strategy.versions.length - 1]!;
  const most = plainDecimal(quantity);
  const symbols = picked.map((item) => item.symbol.trim().toUpperCase());
  const wrongSymbol = (index: number) =>
    !SYMBOL.test(symbols[index]!) ? "The exchange, a colon and the symbol, for example NSE:RELIANCE." : symbols.indexOf(symbols[index]!) !== index ? "Another instrument has this symbol." : undefined;
  const wrong = {
    name: name.trim() === "" ? "Give it a name." : undefined,
    picked: picked.length === 0 ? "Choose at least one instrument." : undefined,
    quantity: isPositiveDecimal(most) ? undefined : "Enter a quantity above zero.",
  };

  if (create.data) return <Issued issued={create.data} onDone={onDone} />;

  function submit(event?: FormEvent) {
    event?.preventDefault();
    setChecked(true);
    if (Object.values(wrong).some(Boolean) || picked.some((_, index) => wrongSymbol(index))) return;
    const body: Schemas["TradingViewSourceCreate"] = {
      name: name.trim(),
      account_id: account.account_id,
      strategy_version_id: version.strategy_version_id,
      instruments: picked.map((item, index) => ({ instrument_id: item.id, tradingview_symbol: symbols[index]! })),
      max_quantity: most,
      max_per_minute: 10,
    };
    create.mutate({ body, key: keyFor(body) }, { onSuccess: reset });
  }

  return (
    <Card title="Connect TradingView">
      <form onSubmit={submit} noValidate className="max-w-xl space-y-4">
        <p className="text-sm text-fg-muted">
          For the account {account.name}. Your alerts arrive here as ideas to read, never as orders. What you set here cannot be widened later. For more, connect TradingView once more.
        </p>
        <TextField label="Name" maxLength={80} autoComplete="off" value={name} onChange={(event) => setName(event.target.value)} error={checked ? wrong.name : undefined} />
        <SelectField label="Strategy that the alerts follow" hint="An alert is assessed with the tests of this strategy, so choose the one that is closest to your chart. Without a passed test every alert is refused." value={strategyId} onChange={(event) => setStrategyId(event.target.value)}>
          {strategies.map((item) => (
            <option key={item.strategy_id} value={item.strategy_id}>
              {item.name}
            </option>
          ))}
        </SelectField>
        <fieldset className="space-y-3">
          <legend className="text-sm font-medium">Instruments the alerts may name</legend>
          {picked.map((item, index) => (
            <PickedSymbol
              key={item.id}
              id={item.id}
              value={item.symbol}
              error={checked ? wrongSymbol(index) : undefined}
              onChange={(symbol) => setPicked(picked.map((other) => (other.id === item.id ? { ...other, symbol } : other)))}
              onRemove={() => setPicked(picked.filter((other) => other.id !== item.id))}
            />
          ))}
          {checked && wrong.picked ? <p className="text-sm text-negative-text">{wrong.picked}</p> : null}
          {picked.length < 50 ? <InstrumentPicker onPick={(id) => setPicked((now) => (now.some((item) => item.id === id) ? now : [...now, { id, symbol: "" }]))} /> : null}
        </fieldset>
        <TextField label="Largest quantity of one alert" inputMode="decimal" autoComplete="off" value={quantity} onChange={(event) => setQuantity(event.target.value)} error={checked ? wrong.quantity : undefined} />
        {needsStepUp(create.error) ? null : <FormError error={create.error} />}
        <div className="flex gap-2">
          <Button type="submit" variant="primary" busy={create.isPending}>
            Connect it
          </Button>
          <Button onClick={onDone}>Cancel</Button>
        </div>
      </form>
      {needsStepUp(create.error) ? (
        <div className="mt-4 max-w-xl">
          <StepUpPrompt onConfirmed={() => submit()} />
        </div>
      ) : null}
    </Card>
  );
}

function PickedSymbol({ id, value, error, onChange, onRemove }: { id: string; value: string; error: string | undefined; onChange: (symbol: string) => void; onRemove: () => void }) {
  const instrument = useInstrument(id);
  const name = instrument.data?.symbol ?? "this instrument";
  return (
    <div className="space-y-2 rounded-lg border border-line p-3">
      <TextField
        label={`What TradingView calls ${name}`}
        hint="The exchange and the symbol of the chart you set the alert on."
        placeholder="NSE:RELIANCE"
        autoComplete="off"
        spellCheck={false}
        maxLength={121}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        error={error}
      />
      <Button size="sm" onClick={onRemove} aria-label={`Remove ${name}`}>
        Remove
      </Button>
    </div>
  );
}

/** Shown once, right after the source was made. */
function Issued({ issued, onDone }: { issued: Schemas["TradingViewSourceIssued"]; onDone: () => void }) {
  if (issued.token === "") {
    return (
      <Card title="TradingView is connected">
        <div className="max-w-xl space-y-4 text-sm">
          <p role="status">The answer with the webhook URL was lost on the way, and it is shown only once. Revoke {issued.source.name} below and connect TradingView again.</p>
          <Button onClick={onDone}>Close</Button>
        </div>
      </Card>
    );
  }
  const address = `https://api.${brand.domain}/v1/signals/tradingview?token=${encodeURIComponent(issued.token)}`;
  return (
    <Card title="Set up the alert in TradingView">
      <div className="max-w-xl space-y-4 text-sm">
        <p role="status" className="font-medium">
          Copy the webhook URL now. It is shown only this once.
        </p>
        <ol className="list-decimal space-y-4 pl-5">
          <li>In TradingView, turn on two-factor authentication. It sends webhooks only with that.</li>
          <li>
            <p className="mb-2">Create an alert on the chart. Under Notifications, tick Webhook URL and paste this address. Keep it like a password: whoever has it can send alerts here.</p>
            <CopyField label="Webhook URL" value={address} />
          </li>
          <li>
            <p className="mb-2">Replace the whole Message of the alert with this text. Leave the parts in double braces as they are.</p>
            <AlertMessage quantity={issued.source.max_quantity} />
          </li>
        </ol>
        <Button variant="primary" onClick={onDone}>
          I have copied the address
        </Button>
      </div>
    </Card>
  );
}

export function AlertMessage({ quantity }: { quantity: string }) {
  const [side, setSide] = useState<keyof typeof SIDES>("buy");
  const message = alertMessage(side, quantity);
  return (
    <div className="space-y-3">
      <SelectField label="Kind of alert" value={side} onChange={(event) => setSide(event.target.value as keyof typeof SIDES)}>
        <option value="buy">A price, an indicator or a drawing: it always means buy</option>
        <option value="strategy">A strategy in Pine Script: it says buy or sell itself</option>
      </SelectField>
      <div className="space-y-2">
        <pre aria-label="Message of the alert" className="overflow-x-auto rounded-lg border border-line bg-muted p-3 text-xs">
          {message}
        </pre>
        <CopyButton text={message} what="message" />
      </div>
      <p className="text-fg-muted">You can write a smaller quantity. An alert to sell is listed and refused for now: the tests of a strategy measure what comes after its purchases.</p>
    </div>
  );
}

function CopyField({ label, value }: { label: string; value: string }) {
  return (
    <div className="space-y-2">
      <TextField label={label} readOnly value={value} onFocus={(event) => event.target.select()} />
      <CopyButton text={value} what="address" />
    </div>
  );
}

function CopyButton({ text, what }: { text: string; what: string }) {
  const [copied, setCopied] = useState<string | null>(null);
  return (
    <Button size="sm" onClick={() => void navigator.clipboard?.writeText(text).then(() => setCopied(text))}>
      {copied === text ? "Copied" : `Copy the ${what}`}
    </Button>
  );
}
