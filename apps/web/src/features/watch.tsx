"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowDown, ArrowLeft, ArrowUp, X } from "lucide-react";
import type { Route } from "next";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField, TextField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { copy } from "@/lib/copy";
import { formatDateTime, formatQuantity, isMultipleOf, isPositiveDecimal, plainDecimal } from "@/lib/format";
import { useChangeAlert, useChangeWatchlist, usePriceAlerts, useQuotes, useWatchlists, type AlertChange, type WatchlistChange } from "@/lib/queries";
import { MOST_COMPARED } from "./compare";
import { InstrumentName } from "./instrument-name";
import { InstrumentPicker } from "./order-ticket";

type Watchlist = Schemas["Watchlist"];
type PriceAlert = Schemas["PriceAlert"];
type Instrument = Schemas["Instrument"];

const MAX_ITEMS = 200;

export function WatchScreen() {
  const lists = useWatchlists();
  const [creating, setCreating] = useState(false);
  return (
    <>
      <Link href="/markets" className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0">
        <ArrowLeft aria-hidden="true" className="size-4" />
        {copy.markets}
      </Link>
      <PageHeader
        title={copy.watchlists}
        actions={
          creating ? null : (
            <Button variant="primary" onClick={() => setCreating(true)}>
              New watchlist
            </Button>
          )
        }
      >
        <span>Only you see these. A price alert tells you something; it never places an order.</span>
      </PageHeader>
      <div className="grid items-start gap-4 xl:grid-cols-2">
        <div className="min-w-0 space-y-4">
          {creating ? (
            <Card title="New watchlist">
              <NameForm onDone={() => setCreating(false)} />
            </Card>
          ) : null}
          {lists.isPending ? (
            <Card>
              <Loading label="Loading watchlists" />
            </Card>
          ) : lists.isError ? (
            <Card>
              <Failure error={lists.error} onRetry={() => void lists.refetch()} what="watchlists" />
            </Card>
          ) : lists.data.length === 0 && !creating ? (
            <Card>
              <Empty title="No watchlists yet">Keep the instruments you follow together, in your own order.</Empty>
            </Card>
          ) : (
            lists.data.map((list) => <ListCard key={list.watchlist_id} list={list} />)
          )}
        </div>
        <AlertsCard />
      </div>
    </>
  );
}

function NameForm({ list, instrumentIds = [], onDone }: { list?: Watchlist; instrumentIds?: readonly string[]; onDone: () => void }) {
  const [name, setName] = useState(list?.name ?? "");
  const save = useChangeWatchlist();
  const { keyFor } = useIdempotencyKey();
  function submit(event: FormEvent) {
    event.preventDefault();
    if (name.trim() === "") return;
    const change: WatchlistChange = list
      ? { kind: "replace", list, body: { name: name.trim(), instrument_ids: list.instrument_ids } }
      : { kind: "create", body: { name: name.trim(), instrument_ids: [...instrumentIds] } };
    save.mutate({ change, key: keyFor(change) }, { onSuccess: onDone });
  }
  return (
    <form onSubmit={submit} noValidate className="space-y-3">
      <TextField label="Name of the list" maxLength={60} value={name} onChange={(event) => setName(event.target.value)} />
      <FormError error={save.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Cancel</Button>
        <Button type="submit" variant="primary" busy={save.isPending} disabled={name.trim() === ""}>
          Save list
        </Button>
      </div>
    </form>
  );
}

function ListCard({ list }: { list: Watchlist }) {
  const [mode, setMode] = useState<"view" | "edit" | "delete">("view");
  const quotes = useQuotes(list.instrument_ids);
  const save = useChangeWatchlist();
  const { keyFor } = useIdempotencyKey();
  const run = (change: WatchlistChange) => save.mutate({ change, key: keyFor(change) });
  const replace = (ids: readonly string[]) => run({ kind: "replace", list, body: { name: list.name, instrument_ids: [...ids] } });
  function move(index: number, by: 1 | -1) {
    const ids = [...list.instrument_ids];
    [ids[index], ids[index + by]] = [ids[index + by]!, ids[index]!];
    replace(ids);
  }
  return (
    <Card
      title={list.name}
      aside={
        <>
          {list.instrument_ids.length > 1 ? (
            <Link href={`/markets/compare?ids=${list.instrument_ids.slice(0, MOST_COMPARED).join(",")}` as Route} aria-label={`Compare charts of ${list.name}`} className={buttonClass("secondary", "sm")}>
              Compare
            </Link>
          ) : null}
        <Button size="sm" aria-label={mode === "view" ? `Edit ${list.name}` : `Done editing ${list.name}`} onClick={() => setMode(mode === "view" ? "edit" : "view")}>
          {mode === "view" ? "Edit" : "Done"}
        </Button>
        </>
      }
    >
      {list.instrument_ids.length === 0 ? <p className="text-sm text-fg-muted">Nothing in this list yet. Press Edit to add an instrument.</p> : null}
      <ul aria-label={`Instruments in ${list.name}`} className="divide-y divide-line">
        {list.instrument_ids.map((id, index) => {
          const quote = quotes.data?.find((item) => item.instrument_id === id);
          return (
            <li key={id} className="flex min-h-11 flex-wrap items-center justify-between gap-x-3 gap-y-1 py-1.5 text-sm">
              <Link href={`/markets/${id}`} className="text-accent-text hover:underline">
                <InstrumentName id={id} />
              </Link>
              {mode === "edit" ? (
                <span className="flex gap-1">
                  <Button size="sm" variant="ghost" aria-label={`Move item ${index + 1} up`} disabled={index === 0 || save.isPending} onClick={() => move(index, -1)} icon={<ArrowUp aria-hidden="true" className="size-4" />} />
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={`Move item ${index + 1} down`}
                    disabled={index === list.instrument_ids.length - 1 || save.isPending}
                    onClick={() => move(index, 1)}
                    icon={<ArrowDown aria-hidden="true" className="size-4" />}
                  />
                  <Button size="sm" variant="ghost" aria-label={`Remove item ${index + 1}`} disabled={save.isPending} onClick={() => replace(list.instrument_ids.filter((item) => item !== id))} icon={<X aria-hidden="true" className="size-4" />} />
                </span>
              ) : (
                <span className="flex items-center gap-2">
                  <span className="num font-medium">{quotes.isPending ? "…" : quote?.last ? formatQuantity(quote.last) : <span className="font-normal text-fg-muted">No price</span>}</span>
                  {quote?.last && quote.data_source === "SYNTHETIC" ? <SimulatedBadge /> : null}
                  {quote?.last && quote.stale ? <Badge tone="warning">Out of date</Badge> : null}
                </span>
              )}
              {mode === "view" && quote?.last ? <SharingNotice text={quote.sharing_notice} className="w-full" /> : null}
            </li>
          );
        })}
      </ul>
      {quotes.isError && list.instrument_ids.length > 0 ? <p className="mt-2 text-sm text-warning">Prices could not be loaded, so none are shown.</p> : null}
      <FormError error={save.error} />
      {mode === "edit" ? (
        <div className="mt-4 space-y-4 border-t border-line pt-4">
          {list.instrument_ids.length < MAX_ITEMS ? (
            <InstrumentPicker
              onPick={(id) => {
                if (!list.instrument_ids.includes(id)) replace([...list.instrument_ids, id]);
              }}
            />
          ) : null}
          <NameForm key={list.version} list={list} onDone={() => setMode("view")} />
          <Button size="sm" variant="ghost" onClick={() => setMode("delete")}>
            Delete this list
          </Button>
        </div>
      ) : null}
      {mode === "delete" ? (
        <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-4 text-sm">
          <span>Delete “{list.name}”? This cannot be undone.</span>
          <Button size="sm" variant="danger" busy={save.isPending} onClick={() => run({ kind: "delete", list })}>
            Delete list
          </Button>
          <Button size="sm" onClick={() => setMode("view")}>
            Keep it
          </Button>
        </div>
      ) : null}
    </Card>
  );
}

const ALERT_STATUS: Record<PriceAlert["status"], { text: string; tone: Tone }> = {
  ACTIVE: { text: "Watching", tone: "positive" },
  TRIGGERED: { text: "Reached", tone: "accent" },
  EXPIRED: { text: "Ended", tone: "neutral" },
};

function AlertsCard() {
  const alerts = usePriceAlerts();
  const rows = alerts.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Card title="Price alerts">
      {alerts.isPending ? (
        <Loading label="Loading price alerts" />
      ) : alerts.isError ? (
        <Failure error={alerts.error} onRetry={() => void alerts.refetch()} what="price alerts" />
      ) : rows.length === 0 ? (
        <Empty title="No price alerts yet">Open an instrument in Markets to set one.</Empty>
      ) : (
        <AlertList alerts={rows} />
      )}
      {alerts.hasNextPage ? (
        <div className="mt-3 flex justify-center">
          <Button size="sm" busy={alerts.isFetchingNextPage} onClick={() => void alerts.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
    </Card>
  );
}

function AlertList({ alerts }: { alerts: readonly PriceAlert[] }) {
  return (
    <ul aria-label="Price alerts" className="divide-y divide-line">
      {alerts.map((alert) => (
        <AlertRow key={alert.price_alert_id} alert={alert} />
      ))}
    </ul>
  );
}

function AlertRow({ alert }: { alert: PriceAlert }) {
  const change = useChangeAlert();
  const { keyFor } = useIdempotencyKey();
  const status = ALERT_STATUS[alert.status];
  const rule = `${alert.symbol} ${alert.condition === "ABOVE" ? "at or above" : "at or below"} ${formatQuantity(alert.price)} ${alert.currency}`;
  // Watching again after it was reached a second time is a new request, so its key includes when.
  const run = (body: AlertChange) => change.mutate({ change: body, key: keyFor([body, alert.triggered_at]) });
  return (
    <li className="space-y-1.5 py-3 text-sm first:pt-0 last:pb-0">
      <p className="flex flex-wrap items-center gap-2">
        <Link href={`/markets/${alert.instrument_id}`} className="font-medium text-accent-text hover:underline">
          {rule}
        </Link>
        <Badge tone={status.tone}>{status.text}</Badge>
        {alert.simulated ? <SimulatedBadge /> : null}
      </p>
      {alert.note ? <p>{alert.note}</p> : null}
      {alert.triggered_at ? (
        <p className="text-xs text-fg-muted">
          Reached <span className="num">{formatDateTime(alert.triggered_at)}</span>
          {alert.triggered_price ? (
            <>
              {" "}
              at <span className="num">{formatQuantity(alert.triggered_price)}</span>
            </>
          ) : null}
        </p>
      ) : alert.expires_at ? (
        <p className="text-xs text-fg-muted">
          Until <span className="num">{formatDateTime(alert.expires_at)}</span>
        </p>
      ) : null}
      <SharingNotice text={alert.sharing_notice} />
      <FormError error={change.error} />
      <div className="flex gap-2">
        {alert.status === "ACTIVE" ? null : (
          <Button size="sm" busy={change.isPending} aria-label={`Watch again: ${rule}`} onClick={() => run({ kind: "rearm", id: alert.price_alert_id })}>
            Watch again
          </Button>
        )}
        <Button size="sm" variant="ghost" busy={change.isPending} aria-label={`Delete alert: ${rule}`} onClick={() => run({ kind: "delete", id: alert.price_alert_id })}>
          Delete
        </Button>
      </div>
    </li>
  );
}

/** On one instrument: which of the person's lists it is in, and a price alert for it. */
export function WatchCard({ instrument, hasPrice }: { instrument: Instrument; hasPrice: boolean }) {
  return (
    <Card
      title="Follow it"
      aside={
        <Link href="/markets/watch" className="font-medium text-accent-text hover:underline">
          Your lists and alerts
        </Link>
      }
    >
      <div className="grid gap-6 md:grid-cols-2">
        <InLists instrumentId={instrument.instrument_id} />
        {/* The server can only watch what has prices; anything else it refuses. */}
        {hasPrice ? <AlertForm instrument={instrument} /> : <p className="text-sm text-fg-muted">A price alert can be set once this instrument has prices.</p>}
      </div>
    </Card>
  );
}

function InLists({ instrumentId }: { instrumentId: string }) {
  const lists = useWatchlists();
  const save = useChangeWatchlist();
  const { keyFor } = useIdempotencyKey();
  const [creating, setCreating] = useState(false);
  if (lists.isPending) return <Loading rows={2} label="Loading your watchlists" />;
  if (lists.isError) return <Failure error={lists.error} onRetry={() => void lists.refetch()} what="your watchlists" />;
  function toggle(list: Watchlist) {
    const held = list.instrument_ids.includes(instrumentId);
    const ids = held ? list.instrument_ids.filter((id) => id !== instrumentId) : [...list.instrument_ids, instrumentId];
    const change: WatchlistChange = { kind: "replace", list, body: { name: list.name, instrument_ids: ids } };
    save.mutate({ change, key: keyFor(change) });
  }
  return (
    <fieldset className="space-y-2">
      <legend className="mb-2 text-sm font-semibold">In your watchlists</legend>
      {lists.data.map((list) => (
        <label key={list.watchlist_id} className="flex min-h-11 items-center gap-3 text-sm sm:min-h-8">
          <input
            type="checkbox"
            className="size-5 accent-(--accent-text)"
            checked={list.instrument_ids.includes(instrumentId)}
            disabled={save.isPending}
            onChange={() => toggle(list)}
          />
          {list.name}
        </label>
      ))}
      <FormError error={save.error} />
      {creating ? (
        <NameForm instrumentIds={[instrumentId]} onDone={() => setCreating(false)} />
      ) : (
        <Button size="sm" onClick={() => setCreating(true)}>
          Add to a new list
        </Button>
      )}
    </fieldset>
  );
}

function AlertForm({ instrument }: { instrument: Instrument }) {
  const [condition, setCondition] = useState<PriceAlert["condition"]>("ABOVE");
  const [price, setPrice] = useState("");
  const [note, setNote] = useState("");
  const [until, setUntil] = useState("");
  const create = useChangeAlert();
  const { keyFor, reset } = useIdempotencyKey();
  const text = plainDecimal(price);
  const error =
    text === ""
      ? undefined
      : !isPositiveDecimal(text)
        ? "Enter a number above zero."
        : isMultipleOf(text, instrument.tick_size)
          ? undefined
          : `Must be a multiple of ${formatQuantity(instrument.tick_size)}.`;
  const untilOk = until === "" || until >= new Date().toISOString().slice(0, 10);
  const ready = text !== "" && !error && untilOk;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    const change: AlertChange = {
      kind: "create",
      body: {
        instrument_id: instrument.instrument_id,
        condition,
        price: text,
        ...(note.trim() ? { note: note.trim() } : {}),
        ...(until ? { expires_at: `${until}T23:59:59Z` } : {}),
      },
    };
    create.mutate(
      { change, key: keyFor(change) },
      {
        onSuccess() {
          reset();
          setPrice("");
          setNote("");
        },
      },
    );
  }

  return (
    <form onSubmit={submit} noValidate className="space-y-3">
      <h3 className="text-sm font-semibold">Price alert</h3>
      <div className="grid grid-cols-2 gap-3">
        <SelectField label="Tell me when it is" value={condition} onChange={(event) => setCondition(event.target.value === "BELOW" ? "BELOW" : "ABOVE")}>
          <option value="ABOVE">At or above</option>
          <option value="BELOW">At or below</option>
        </SelectField>
        <TextField label={`Price (${instrument.quote_currency})`} inputMode="decimal" value={price} error={error} onChange={(event) => setPrice(event.target.value)} />
      </div>
      <TextField label="Note to yourself (optional)" maxLength={140} value={note} onChange={(event) => setNote(event.target.value)} />
      <TextField label="Last day (optional)" type="date" value={until} error={untilOk ? undefined : "Choose today or later."} onChange={(event) => setUntil(event.target.value)} />
      <FormError error={create.error} />
      <Button type="submit" busy={create.isPending} disabled={!ready}>
        Set the alert
      </Button>
      <p role="status" className="text-sm font-medium">
        {create.isSuccess && text === "" ? "Alert set. It tells you once, then waits until you ask it to watch again." : ""}
      </p>
    </form>
  );
}
