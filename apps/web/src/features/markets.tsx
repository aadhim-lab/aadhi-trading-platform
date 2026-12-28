"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft, Search } from "lucide-react";
import type { Route } from "next";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { CandleChart } from "@/components/ui/candle-chart";
import { Card, Stat } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { SelectField, TextField } from "@/components/ui/field";
import { Freshness } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { ASSET_CLASS, DATA_SOURCE, copy } from "@/lib/copy";
import { formatDateTime, formatQuantity, priced } from "@/lib/format";
import { CorporateActionsCard } from "./corporate-actions";
import { IntervalPicker } from "./interval-picker";
import { ConditionsCard } from "./market-context";
import { NewsCard } from "./news";
import { OptionChainCard } from "./option-chain";
import { PayoffCard } from "./payoff";
import { WatchCard } from "./watch";
import { useCandles, useInstrument, useInstruments, useQuotes, PRICED_VENUE, type InstrumentFilter } from "@/lib/queries";

type Instrument = Schemas["Instrument"];
type Quote = Schemas["Quote"];
type Interval = Schemas["CandleInterval"];

/** A price in its own currency, exactly as sent. */
function Price({ value, currency }: { value: string | null | undefined; currency: string }) {
  if (value === null || value === undefined) return <span className="text-fg-muted">No price</span>;
  return (
    <span className="num">
      {formatQuantity(value)} <span className="text-xs text-fg-muted">{currency}</span>
    </span>
  );
}

/** Where the price comes from. Made-up prices carry the simulated mark (rule 7). */
function SourceBadge({ source }: { source: Schemas["DataSource"] }) {
  return source === "SYNTHETIC" ? <SimulatedBadge /> : <Badge>{DATA_SOURCE[source]}</Badge>;
}

function StaleBadge({ quote }: { quote: Quote | undefined }) {
  // Without a price there is nothing to be out of date; "No price" already says it.
  return quote?.stale && quote.last ? <Badge tone="warning">Out of date</Badge> : null;
}

export function MarketsScreen() {
  const [draft, setDraft] = useState("");
  const [filter, setFilter] = useState<InstrumentFilter>({ q: "", assetClass: "", venue: "" });
  const [everything, setEverything] = useState(false);
  // Only the simulated market has prices for now, so a newcomer starts there. A search looks everywhere.
  const pricedOnly = !everything && filter.q === "";
  const instruments = useInstruments(pricedOnly ? { ...filter, venue: PRICED_VENUE } : filter);
  const rows = instruments.data?.pages.flatMap((page) => page.items) ?? [];
  const quotes = useQuotes(rows.map((row) => row.instrument_id));
  const quoteOf = new Map(quotes.data?.map((quote) => [quote.instrument_id, quote]));

  function search(event: FormEvent) {
    event.preventDefault();
    setFilter((current) => ({ ...current, q: draft.trim() }));
  }

  const columns: ReadonlyArray<Column<Instrument>> = [
    {
      key: "symbol",
      header: "Instrument",
      primary: true,
      cell: (instrument) => (
        <Link href={`/markets/${instrument.instrument_id}`} className="group block">
          <span className="font-semibold text-accent-text group-hover:underline">{instrument.symbol}</span>{" "}
          <span className="text-xs text-fg-muted">{instrument.venue}</span>
          {instrument.name ? <span className="block text-xs font-normal text-fg-muted">{instrument.name}</span> : null}
        </Link>
      ),
    },
    { key: "class", header: "Type", cell: (instrument) => ASSET_CLASS[instrument.asset_class] },
    {
      key: "last",
      header: "Last",
      numeric: true,
      cell: (instrument) =>
        quotes.isPending ? (
          <span className="text-fg-muted">…</span>
        ) : (
          <Price value={quoteOf.get(instrument.instrument_id)?.last} currency={instrument.quote_currency} />
        ),
    },
    {
      key: "bid",
      header: "Bid",
      numeric: true,
      cell: (instrument) => formatOptional(quoteOf.get(instrument.instrument_id)?.bid),
    },
    {
      key: "ask",
      header: "Ask",
      numeric: true,
      cell: (instrument) => formatOptional(quoteOf.get(instrument.instrument_id)?.ask),
    },
    {
      key: "source",
      header: "Prices",
      cell: (instrument) => (
        <span className="flex flex-wrap items-center gap-1">
          <SourceBadge source={instrument.data_source} />
          <StaleBadge quote={quoteOf.get(instrument.instrument_id)} />
          {instrument.status === "ACTIVE" ? null : <Badge tone="warning">{instrument.status === "SUSPENDED" ? "Suspended" : "Delisted"}</Badge>}
          <SharingNotice text={quoteOf.get(instrument.instrument_id)?.sharing_notice ?? instrument.sharing_notice} className="w-full" />
        </span>
      ),
    },
  ];

  return (
    <>
      <PageHeader
        title={copy.markets}
        actions={
          <Link href="/markets/watch" className={buttonClass("secondary")}>
            {copy.watchlists}
          </Link>
        }
      >
        Search every instrument the platform knows, with its latest price and where that price comes from.
      </PageHeader>
      <form onSubmit={search} className="mb-4 grid gap-3 sm:grid-cols-[1fr_12rem_auto] sm:items-end">
        <TextField
          label="Search"
          placeholder="Symbol, name or ISIN"
          maxLength={64}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
        />
        <SelectField
          label="Type"
          value={filter.assetClass}
          onChange={(event) => setFilter((current) => ({ ...current, assetClass: event.target.value as InstrumentFilter["assetClass"] }))}
        >
          <option value="">All types</option>
          {Object.entries(ASSET_CLASS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </SelectField>
        <Button type="submit" icon={<Search aria-hidden="true" className="size-4" />}>
          Search
        </Button>
      </form>
      {filter.q === "" ? (
        <p className="mb-3 flex flex-wrap items-center gap-x-3 text-sm text-fg-muted">
          {pricedOnly ? "Showing the simulated market, where paper orders trade." : "Showing every instrument, also those without a price."}
          <Button variant="ghost" size="sm" onClick={() => setEverything(pricedOnly)}>
            {pricedOnly ? "Show every instrument" : "Show the simulated market"}
          </Button>
        </p>
      ) : null}
      <Card flush>
        {instruments.isPending ? (
          <Loading rows={8} label="Loading instruments" />
        ) : instruments.isError ? (
          <Failure error={instruments.error} onRetry={() => void instruments.refetch()} what="instruments" />
        ) : rows.length === 0 ? (
          <Empty title="No instrument matches">Try a shorter search, or another type.</Empty>
        ) : (
          <DataList caption="Instruments" columns={columns} rows={rows} rowKey={(row) => row.instrument_id} />
        )}
        {quotes.isError && rows.length > 0 ? (
          <p role="alert" className="border-t border-line px-4 py-2 text-sm text-warning">
            Prices could not be loaded, so none are shown.
          </p>
        ) : null}
      </Card>
      {instruments.hasNextPage ? (
        <div className="mt-4 flex justify-center">
          <Button busy={instruments.isFetchingNextPage} onClick={() => void instruments.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
    </>
  );
}

function formatOptional(value: string | null | undefined) {
  return value === null || value === undefined ? <span className="text-fg-muted">—</span> : formatQuantity(value);
}

export function InstrumentScreen({ instrumentId }: { instrumentId: string }) {
  const instrument = useInstrument(instrumentId);
  const quotes = useQuotes([instrumentId]);
  const [interval, setInterval] = useState<Interval>("15m");
  const quote = priced(quotes.data?.[0]);
  const back = (
    <Link href="/markets" className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0">
      <ArrowLeft aria-hidden="true" className="size-4" />
      {copy.markets}
    </Link>
  );

  if (instrument.isPending) {
    return (
      <>
        {back}
        <Loading rows={6} label="Loading the instrument" />
      </>
    );
  }
  if (instrument.isError) {
    return (
      <>
        {back}
        <Failure error={instrument.error} onRetry={() => void instrument.refetch()} what="this instrument" />
      </>
    );
  }
  const data = instrument.data;

  return (
    <>
      {back}
      <PageHeader title={`${data.symbol} · ${data.venue}`}>
        {data.name ? <span>{data.name}</span> : null}
        <Badge>{ASSET_CLASS[data.asset_class]}</Badge>
        <SourceBadge source={data.data_source} />
        {data.status === "ACTIVE" ? (
          <Link href={`/trade?instrument=${data.instrument_id}`} className={buttonClass("primary", "sm")}>
            {copy.trade}
          </Link>
        ) : (
          <Badge tone="warning">{data.status === "SUSPENDED" ? "Suspended" : "Delisted"}</Badge>
        )}
      </PageHeader>
      {/* It stands above everything on this page, because the conditions below are worked out from the same prices. */}
      <SharingNotice text={quote?.sharing_notice ?? data.sharing_notice} className="mb-4" />
      <div className="space-y-4">
        <Card title="Latest price" aside={quote ? <Freshness asOf={quote.as_of} staleAfterMs={15_000} /> : null}>
          {quotes.isPending ? (
            <Loading rows={2} label="Loading the price" />
          ) : quotes.isError ? (
            <Failure error={quotes.error} onRetry={() => void quotes.refetch()} what="the price" />
          ) : !quote ? (
            <Empty title="No price yet for this instrument" />
          ) : (
            <>
              {quote.stale ? (
                <p role="status" className="mb-4 rounded-lg bg-warning-soft px-3 py-2 text-sm font-medium text-warning">
                  This price is out of date. New orders on it are refused until fresh prices arrive.
                </p>
              ) : null}
              <dl className="grid grid-cols-2 gap-x-4 gap-y-5 md:grid-cols-4">
                <Stat label="Last">
                  <Price value={quote.last} currency={data.quote_currency} />
                </Stat>
                <Stat label="Bid" hint={quote.bid_size ? `Size ${formatQuantity(quote.bid_size)}` : undefined}>
                  <Price value={quote.bid} currency={data.quote_currency} />
                </Stat>
                <Stat label="Ask" hint={quote.ask_size ? `Size ${formatQuantity(quote.ask_size)}` : undefined}>
                  <Price value={quote.ask} currency={data.quote_currency} />
                </Stat>
                <Stat label="Volume">{formatOptional(quote.volume)}</Stat>
              </dl>
              {/* With nobody bidding or asking, as after hours, there is nothing to say about sizes. */}
              {quote.bid || quote.ask ? (
                <p className="mt-4 text-xs text-fg-muted">
                  {quote.bid_size || quote.ask_size
                    ? "Size is what is on offer at the best price on each side. Prices further away are not in this feed, so none are shown."
                    : "This feed does not say how much is on offer at these prices, so no size is shown."}
                </p>
              ) : null}
            </>
          )}
        </Card>

        <Card
          title="Price history"
          aside={
            <>
              <Link href={`/markets/compare?ids=${data.instrument_id}` as Route} className="inline-flex min-h-11 items-center text-xs font-semibold text-accent-text hover:underline sm:min-h-7">
                Compare
              </Link>
              <IntervalPicker value={interval} onChange={setInterval} />
            </>
          }
        >
          <History instrumentId={instrumentId} interval={interval} symbol={data.symbol} />
        </Card>

        {data.underlying_instrument_id ? null : <OptionChainCard key={data.instrument_id} instrument={data} />}

        <PayoffCard instrument={data} />

        <ConditionsCard instrumentId={instrumentId} interval={interval} />

        <WatchCard instrument={data} hasPrice={Boolean(quote?.last)} />

        <CorporateActionsCard instrument={data} />

        <NewsCard instrument={data} />

        <Card title="Trading rules">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-4 text-sm md:grid-cols-4">
            <Rule label="Tick size" value={formatQuantity(data.tick_size)} />
            <Rule label="Lot size" value={formatQuantity(data.lot_size)} />
            {data.min_quantity ? <Rule label="Smallest quantity" value={formatQuantity(data.min_quantity)} /> : null}
            <Rule label="Priced in" value={data.quote_currency} />
            {data.calendar ? <Rule label="Trading hours" value={data.calendar === "24x7" ? "Always open" : data.calendar} /> : null}
            {data.isin ? <Rule label="ISIN" value={data.isin} /> : null}
            {data.expiry ? <Rule label="Expires" value={formatDateTime(data.expiry)} /> : null}
            {data.option_type ? <Rule label="Kind" value={data.option_type === "CALL" ? "Call" : "Put"} /> : null}
            {data.strike ? <Rule label="Strike" value={formatQuantity(data.strike)} /> : null}
          </dl>
          {data.underlying_instrument_id ? (
            <p className="mt-4 text-sm">
              {data.settlement_type === "CASH" ? "At its end it is closed and paid out in cash. Nothing is delivered. " : null}
              <Link href={`/markets/${data.underlying_instrument_id}` as Route} className="font-medium text-accent-text hover:underline">
                See all futures and options of this market
              </Link>
            </p>
          ) : null}
        </Card>
      </div>
    </>
  );
}

function Rule({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs text-fg-muted">{label}</dt>
      <dd className="num mt-0.5 font-medium">{value}</dd>
    </div>
  );
}

function History({ instrumentId, interval, symbol }: { instrumentId: string; interval: Interval; symbol: string }) {
  const candles = useCandles(instrumentId, interval);
  if (candles.isPending) return <Loading rows={5} label="Loading price history" />;
  if (candles.isError) return <Failure error={candles.error} onRetry={() => void candles.refetch()} what="price history" />;
  if (candles.data.items.length === 0) {
    return <Empty title="No price history for this period">The market may have been closed. Try a longer candle.</Empty>;
  }
  return (
    <>
      <CandleChart candles={candles.data.items} label={`Price history of ${symbol}`} />
      <SharingNotice text={candles.data.sharing_notice} className="mt-3" />
    </>
  );
}
