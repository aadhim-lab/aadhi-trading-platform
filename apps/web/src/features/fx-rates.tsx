"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState, type FormEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField, TextField } from "@/components/ui/field";
import { More } from "@/components/ui/more";
import { Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { formatDateTime, formatQuantity, fromLocalInput, isPositiveDecimal, toLocalInput } from "@/lib/format";
import { useFxRates, usePortfolio, useRecordFxRate } from "@/lib/queries";

type Portfolio = Schemas["Portfolio"];
type Origin = Schemas["FxRateOrigin"];

/** Neither is market data, and neither may read as if it were confirmed. */
export const RATE_ORIGIN: Record<Origin, string> = { USER_PROVIDED: "Entered by hand, not confirmed", SIMULATED: "Made up for simulation" };

function Rate({ rate }: { rate: Schemas["FxRateUsed"] | Schemas["FxRate"] }) {
  return (
    <>
      <p className="flex flex-wrap items-center gap-2">
        <span className="num font-medium">
          1 {rate.from_currency} = {formatQuantity(rate.rate)} {rate.to_currency}
        </span>
        <Badge tone="warning">{RATE_ORIGIN[rate.origin]}</Badge>
        {"stale" in rate && rate.stale ? <Badge tone="warning">Out of date</Badge> : null}
      </p>
      <p className="text-xs text-fg-muted">
        From <span className="num">{formatDateTime(rate.as_of)}</span>
      </p>
    </>
  );
}

/** Currencies of this account that are not its own: those in use and those still without a rate. */
function foreignCurrencies(data: Portfolio): { missing: string[]; all: string[] } {
  const missing = (data.absences ?? []).filter((item) => item.field.startsWith("fx:")).map((item) => item.field.slice(3));
  const all = new Set([...missing, ...(data.fx_rates ?? []).map((rate) => rate.from_currency), ...data.cash.map((money) => money.currency)]);
  all.delete(data.base_currency);
  return { missing: [...new Set(missing)].sort(), all: [...all].sort() };
}

/** The rates that value this account in its own currency. Shown only for an account that needs one. */
export function FxRatesCard({ accountId }: { accountId: string }) {
  const portfolio = usePortfolio(accountId);
  const [recording, setRecording] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const data = portfolio.data;
  const { missing, all } = data ? foreignCurrencies(data) : { missing: [], all: [] };
  if (!data || all.length === 0) return null;
  const used = data.fx_rates ?? [];
  return (
    <Card
      title="Currency conversion"
      aside={
        recording ? null : (
          <Button size="sm" onClick={() => setRecording(true)}>
            Enter a rate
          </Button>
        )
      }
    >
      <div className="space-y-3 text-sm">
        <p className="text-fg-muted">
          There is no currency feed here, so amounts are converted only at rates a person enters. A rate values this account alone. Realised
          profit and fees use the rate at the time of each trade; everything held now uses the newest one.
        </p>
        {missing.length > 0 ? (
          <p className="font-medium text-warning">
            No rate for {missing.join(", ")} yet, so those amounts are left out of the totals in {data.base_currency}.
          </p>
        ) : null}
        {recording ? <RateForm accountId={accountId} currencies={missing.length > 0 ? [...missing, ...all.filter((item) => !missing.includes(item))] : all} base={data.base_currency} onDone={() => setRecording(false)} /> : null}
        {used.length > 0 ? (
          <ul aria-label="Rates in use" className="divide-y divide-line">
            {used.map((rate) => (
              <li key={rate.from_currency} className="py-2 first:pt-0 last:pb-0">
                <Rate rate={rate} />
              </li>
            ))}
          </ul>
        ) : null}
        <Button size="sm" variant="ghost" aria-expanded={showAll} onClick={() => setShowAll(!showAll)}>
          {showAll ? "Hide earlier rates" : "Show every rate entered"}
        </Button>
        {showAll ? <History accountId={accountId} /> : null}
      </div>
    </Card>
  );
}

/** After this long the ledger calls a rate out of date, and no idea is costed with it. */
const OUT_OF_DATE_AFTER_MS = 4 * 86_400_000;

/**
 * Enters the rate one idea lacked, where the person reads that it was lacking. The card above
 * is not there for an account that has never held the other currency.
 */
export function EnterRate({ accountId, from, base }: { accountId: string; from: string; base: string }) {
  const [step, setStep] = useState<"closed" | "open" | "saved" | "saved-old">("closed");
  if (step === "saved") return <p role="status">The rate was saved. This decision stays as it was; new ideas use the rate with the latest time.</p>;
  if (step === "open") {
    const done = (asOf?: string) => setStep(!asOf ? "closed" : Date.now() - Date.parse(asOf) > OUT_OF_DATE_AFTER_MS ? "saved-old" : "saved");
    return <RateForm accountId={accountId} currencies={[from]} base={base} onDone={done} />;
  }
  return (
    <>
      {step === "saved-old" ? (
        <p role="status">The rate was saved, but the time it applies from is more than four days ago. New ideas need a newer one, unless you have entered it already.</p>
      ) : null}
      <Button size="sm" onClick={() => setStep("open")}>
        Enter a rate
      </Button>
    </>
  );
}

function History({ accountId }: { accountId: string }) {
  const query = useFxRates(accountId);
  const rows = query.data?.pages.flatMap((page) => page.items) ?? [];
  if (query.isPending) return <Loading rows={2} label="Loading rates" />;
  if (query.isError) return <Failure error={query.error} onRetry={() => void query.refetch()} what="the rates" />;
  if (rows.length === 0) return <p>No rate has been entered.</p>;
  return (
    <>
      <ul aria-label="Every rate entered" className="divide-y divide-line">
        {rows.map((rate) => (
          <li key={rate.fx_rate_id} className="py-2 first:pt-0 last:pb-0">
            <Rate rate={rate} />
          </li>
        ))}
      </ul>
      <More query={query} />
    </>
  );
}

function RateForm({ accountId, currencies, base, onDone }: { accountId: string; currencies: string[]; base: string; onDone: (savedAsOf?: string) => void }) {
  const [from, setFrom] = useState(currencies[0]!);
  const [rate, setRate] = useState("");
  const [asOf, setAsOf] = useState(() => toLocalInput(new Date()));
  const [origin, setOrigin] = useState<Origin>("USER_PROVIDED");
  const record = useRecordFxRate(accountId);
  const { keyFor } = useIdempotencyKey();
  // A comma is refused, not taken out: 88,25 would become 8825.
  const value = rate.trim();
  const time = fromLocalInput(asOf);
  const ready = isPositiveDecimal(value) && time !== null;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    const body: Schemas["FxRateDraft"] = { from_currency: from, rate: value, as_of: time, origin };
    record.mutate({ body, key: keyFor(body) }, { onSuccess: () => onDone(time) });
  }

  return (
    <form onSubmit={submit} noValidate className="space-y-3 rounded-lg border border-line p-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <SelectField label="Currency" value={from} onChange={(event) => setFrom(event.target.value)}>
          {currencies.map((item) => (
            <option key={item}>{item}</option>
          ))}
        </SelectField>
        <TextField
          label={`${base} for 1 ${from}`}
          inputMode="decimal"
          value={rate}
          error={rate && !isPositiveDecimal(value) ? "Enter a number above zero, without commas." : undefined}
          onChange={(event) => setRate(event.target.value)}
        />
        <TextField label="Applies from" type="datetime-local" step={1} hint="Enter the time of the oldest trade to convert it too." value={asOf} onChange={(event) => setAsOf(event.target.value)} />
        <SelectField label="Where it comes from" value={origin} onChange={(event) => setOrigin(event.target.value as Origin)}>
          <option value="USER_PROVIDED">My own source, such as my bank</option>
          <option value="SIMULATED">Made up, to try things out</option>
        </SelectField>
      </div>
      <p className="text-xs text-fg-muted">A rate is never changed. To correct one, enter another for the same time.</p>
      <FormError error={record.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={() => onDone()}>Cancel</Button>
        <Button type="submit" variant="primary" busy={record.isPending} disabled={!ready}>
          Save rate
        </Button>
      </div>
    </form>
  );
}
