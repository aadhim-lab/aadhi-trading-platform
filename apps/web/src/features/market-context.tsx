"use client";

import type { Schemas } from "@aadhi/contracts";
import { Decimal } from "@aadhi/sdk";
import Link from "next/link";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Card, Stat } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Failure, Loading } from "@/components/ui/states";
import {
  CONTEXT_REASON,
  CORPORATE_ACTION,
  DATA_SOURCE,
  DRIFT,
  EVENT_FEED,
  EVENT_ORIGIN,
  FEED_REASON,
  INDICATOR,
  TREND,
  VOLATILITY_REGIME,
  humanize,
} from "@/lib/copy";
import { formatDateTime, formatDay, formatPercent, formatQuantity, shorten, webAddress } from "@/lib/format";
import { useMarketContext } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";

type Interval = Schemas["CandleInterval"];
type Regime = Schemas["InstrumentRegime"];
type Pair = Schemas["PairCorrelation"];
type MarketEvent = Schemas["MarketEvent"];
type Feed = Schemas["EventFeedState"];

const NONE = <span className="text-fg-muted">Not known</span>;
const DRIFT_TONE: Partial<Record<string, Tone>> = { DRIFT: "warning" };

/** Averages come with many decimals. Two are enough, but the price of a small coin needs eight. */
function roundedPrice(value: string): string {
  const exact = Decimal.from(value);
  return exact.abs().compare("1") >= 0 ? rounded(value) : formatQuantity(exact.round(8, "HALF_EVEN").toString());
}

/** A ratio, an index or a correlation. More than two decimals would claim more than is known. */
function rounded(value: string): string {
  return formatQuantity(Decimal.from(value).round(2, "HALF_EVEN").toString());
}

function indicatorText({ kind, value }: Schemas["IndicatorValue"]) {
  if (!value) return NONE;
  if (kind === "ROC") return `${rounded(value)}%`;
  return kind === "RSI" ? rounded(value) : roundedPrice(value);
}

/** A share such as "0.0123" as "1.23%". */
function share(value: string): string {
  return formatPercent(Decimal.from(value).mul("100").toString());
}

function Reasons({ codes }: { codes: ReadonlyArray<Regime["reasons"][number] | Pair["reasons"][number]> }) {
  return (
    <>
      {codes.map((code) => (
        <span key={code} className="block">
          {CONTEXT_REASON[code]}
        </span>
      ))}
    </>
  );
}

function AverageMove({ regime }: { regime: Regime }) {
  if (!regime.mean_return) return NONE;
  return (
    <>
      <span className="block">{share(regime.mean_return)}</span>
      {regime.mean_return_low && regime.mean_return_high ? (
        <span className="block text-xs font-normal text-fg-muted">
          {share(regime.mean_return_low)} to {share(regime.mean_return_high)}
        </span>
      ) : null}
    </>
  );
}

/** What rules and which prices the figures come from, so that anyone can work them out again. */
function Basis({ context }: { context: Schemas["MarketContext"] }) {
  return (
    <p className="text-xs text-fg-muted">
      This describes past prices by fixed rules (<span className="num">{context.model_version}</span>). It is not a forecast and not advice. The ranges are 90% ranges.
    </p>
  );
}

/** One instrument: which way it has been going, how much it swings, and the usual indicators. */
export function ConditionsCard({ instrumentId, interval }: { instrumentId: string; interval: Interval }) {
  const query = useMarketContext([instrumentId], interval);
  const regime = query.data?.instruments[0];
  return (
    <Card title="Trend and indicators" aside={regime ? <SourceMark regime={regime} /> : null}>
      {query.isPending ? (
        <Loading rows={3} label="Loading the trend and indicators" />
      ) : query.isError ? (
        <Failure error={query.error} onRetry={() => void query.refetch()} what="the trend and indicators" />
      ) : !regime || regime.bars === 0 ? (
        <p className="text-sm">There are no finished candles of this length yet, so nothing can be worked out.</p>
      ) : (
        <div className="space-y-4">
          {regime.reasons.length > 0 ? (
            <div role="status" className="rounded-lg bg-warning-soft px-3 py-2 text-sm font-medium text-warning">
              <Reasons codes={regime.reasons} />
            </div>
          ) : null}
          <dl className="grid grid-cols-2 gap-x-4 gap-y-5 md:grid-cols-4">
            <Stat label="Trend">{regime.trend ? TREND[regime.trend] : NONE}</Stat>
            <Stat
              label="Average move per candle"
              hint={regime.mean_return_low && regime.mean_return_high ? `${share(regime.mean_return_low)} to ${share(regime.mean_return_high)}` : undefined}
            >
              {regime.mean_return ? share(regime.mean_return) : NONE}
            </Stat>
            <Stat label="Usual swing per candle">{regime.volatility ? share(regime.volatility) : NONE}</Stat>
            <Stat label="Swings lately" hint={regime.volatility_ratio ? `${rounded(regime.volatility_ratio)} times the whole period` : undefined}>
              {regime.volatility_regime ? VOLATILITY_REGIME[regime.volatility_regime] : NONE}
            </Stat>
          </dl>
          <dl aria-label="Indicators" className="grid gap-x-6 text-sm sm:grid-cols-2">
            {regime.indicators.map((item) => (
              <div key={`${item.kind}-${item.period}`} className="flex items-baseline justify-between gap-4 border-b border-line py-2">
                <dt className="text-fg-muted">
                  {INDICATOR[item.kind]} <span className="num">({item.period})</span>
                </dt>
                <dd className="num text-right font-medium">{indicatorText(item)}</dd>
              </div>
            ))}
          </dl>
          <p className="text-xs text-fg-muted">
            From <span className="num">{regime.bars}</span> finished candles
            {regime.first_bar && regime.last_bar ? (
              <>
                , <span className="num">{formatDateTime(regime.first_bar)}</span> to <span className="num">{formatDateTime(regime.last_bar)}</span>
              </>
            ) : null}
            . Data version{" "}
            <span className="num" title={regime.data_version}>
              {shorten(regime.data_version)}
            </span>
            .
          </p>
          <Basis context={query.data} />
        </div>
      )}
    </Card>
  );
}

function SourceMark({ regime }: { regime: Regime }) {
  return regime.data_source === "SYNTHETIC" ? <SimulatedBadge /> : <Badge>{DATA_SOURCE[regime.data_source]}</Badge>;
}

const REGIMES: ReadonlyArray<Column<Regime>> = [
  {
    key: "instrument",
    header: "Instrument",
    primary: true,
    cell: (item) => (
      <Link href={`/markets/${item.instrument_id}`} className="hover:underline">
        <InstrumentName id={item.instrument_id} />
      </Link>
    ),
  },
  { key: "trend", header: "Trend", cell: (item) => (item.trend ? TREND[item.trend] : NONE) },
  { key: "move", header: "Average move per candle", numeric: true, cell: (item) => <AverageMove regime={item} /> },
  { key: "swing", header: "Usual swing", numeric: true, cell: (item) => (item.volatility ? share(item.volatility) : NONE) },
  { key: "lately", header: "Swings lately", cell: (item) => (item.volatility_regime ? VOLATILITY_REGIME[item.volatility_regime] : NONE) },
  {
    key: "data",
    header: "Prices",
    cell: (item) => (
      <span className="block space-y-1">
        <SourceMark regime={item} />
        {item.reasons.length > 0 ? (
          <span className="block text-xs text-warning">
            <Reasons codes={item.reasons} />
          </span>
        ) : null}
      </span>
    ),
  },
];

const PAIRS: ReadonlyArray<Column<Pair>> = [
  {
    key: "pair",
    header: "Pair",
    primary: true,
    cell: (item) => (
      <span className="flex flex-wrap gap-x-2">
        <InstrumentName id={item.instrument_ids[0]!} />
        <span className="font-normal text-fg-muted">and</span>
        <InstrumentName id={item.instrument_ids[1]!} />
      </span>
    ),
  },
  {
    key: "correlation",
    header: "Together, from −1 to 1",
    numeric: true,
    cell: (item) =>
      item.correlation ? (
        <>
          <span className="block font-medium">{rounded(item.correlation)}</span>
          {item.low && item.high ? (
            <span className="block text-xs text-fg-muted">
              {rounded(item.low)} to {rounded(item.high)}
            </span>
          ) : null}
        </>
      ) : (
        <span className="text-fg-muted">{item.blocked ? "Cannot be compared" : "Not known"}</span>
      ),
  },
  {
    key: "change",
    header: "Earlier, then lately",
    numeric: true,
    cell: (item) => (item.earlier && item.recent ? `${rounded(item.earlier)}, then ${rounded(item.recent)}` : NONE),
  },
  {
    key: "drift",
    header: "Has it changed?",
    cell: (item) => (
      <span className="block space-y-1">
        {item.drift ? <Badge tone={DRIFT_TONE[item.drift] ?? "neutral"}>{DRIFT[item.drift]}</Badge> : null}
        {item.reasons.length > 0 ? (
          <span className="block text-xs text-warning">
            <Reasons codes={item.reasons} />
          </span>
        ) : null}
      </span>
    ),
  },
  { key: "bars", header: "Shared candles", numeric: true, cell: (item) => item.aligned_bars },
];

/** Several instruments: how each has been moving, whether they move together, and what happened to them. */
export function TogetherCards({ instrumentIds, interval }: { instrumentIds: readonly string[]; interval: Interval }) {
  const query = useMarketContext(instrumentIds, interval);
  if (query.isPending) {
    return (
      <Card title="How they have been moving">
        <Loading rows={4} label="Loading how they have been moving" />
      </Card>
    );
  }
  if (query.isError) {
    return (
      <Card title="How they have been moving">
        <Failure error={query.error} onRetry={() => void query.refetch()} what="how they have been moving" />
      </Card>
    );
  }
  const context = query.data;
  const simulated = context.instruments.some((item) => item.data_source === "SYNTHETIC") ? <SimulatedBadge /> : null;
  return (
    <>
      <Card title="How they have been moving" flush>
        <DataList caption="How they have been moving" columns={REGIMES} rows={context.instruments} rowKey={(item) => item.instrument_id} />
      </Card>
      {context.correlations.length > 0 ? (
        <Card title="Do they move together?" aside={simulated} flush>
          <DataList caption="Do they move together?" columns={PAIRS} rows={context.correlations} rowKey={(item) => item.instrument_ids.join()} />
          <p className="border-t border-line px-4 py-3 text-xs text-fg-muted">
            1 means they rise and fall together, −1 that one rises when the other falls, and 0 no link. It can change without warning.
          </p>
        </Card>
      ) : null}
      <EventsCard events={context.events} feeds={context.event_feeds} />
      <Basis context={context} />
    </>
  );
}

function EventsCard({ events, feeds }: { events: readonly MarketEvent[]; feeds: readonly Feed[] }) {
  const missing = feeds.filter((feed) => !feed.available);
  return (
    <Card title="Corporate actions and headlines">
      {events.length === 0 ? (
        <p className="text-sm">None were found for this period.</p>
      ) : (
        <ul aria-label="Corporate actions and headlines" className="divide-y divide-line">
          {events.toReversed().map((event) => (
            <EventRow key={`${event.instrument_id}-${event.kind}-${event.reference ?? event.title}-${event.date}`} event={event} />
          ))}
        </ul>
      )}
      {missing.length > 0 ? (
        <div className="mt-3 border-t border-line pt-3 text-xs text-fg-muted">
          <p className="font-medium">Not shown</p>
          <ul aria-label="Not shown">
            {missing.map((feed) => (
              <li key={`${feed.instrument_id}-${feed.feed}`}>
                {EVENT_FEED[feed.feed]} of <InstrumentName id={feed.instrument_id} />: {(feed.reason && FEED_REASON[feed.reason]) ?? humanize(feed.reason ?? "not available")}
                {feed.as_of ? (
                  <>
                    , last read <span className="num">{formatDateTime(feed.as_of)}</span>
                  </>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <p className="mt-3 border-t border-line pt-3 text-xs text-fg-muted">
        These are not used in any figure above. Headlines are the publishers&apos; words and are not checked here. The full credit for a news source is on the
        instrument&apos;s own page.
      </p>
    </Card>
  );
}

function EventRow({ event }: { event: MarketEvent }) {
  // Third-party text is shown as text, and only a web address becomes a link.
  const href = event.kind === "NEWS" && event.reference ? webAddress(event.reference) : null;
  const title = event.kind === "NEWS" ? (event.title ?? "Headline without a title") : CORPORATE_ACTION[event.kind];
  return (
    <li className="space-y-1 py-3 text-sm first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Link href={`/markets/${event.instrument_id}`} className="hover:underline">
          <InstrumentName id={event.instrument_id} />
        </Link>
        {href ? (
          <a href={href} target="_blank" rel="noopener noreferrer" className="min-w-0 font-medium break-words text-accent-text hover:underline">
            {title}
            <span className="sr-only"> (opens the publisher&apos;s site)</span>
          </a>
        ) : (
          <span className="min-w-0 font-medium break-words">{title}</span>
        )}
        {event.simulated ? <SimulatedBadge /> : null}
        {event.in_window ? null : <Badge>Outside these candles</Badge>}
      </div>
      <p className="text-xs text-fg-muted">
        <span className="num">{formatDay(event.date)}</span>. {EVENT_ORIGIN[event.origin]}
        {event.kind === "NEWS" ? `: ${[event.publisher, event.source].filter(Boolean).join(", through ")}` : null}
        {event.seen_at ? (
          <>
            , {event.kind === "NEWS" ? "first seen" : "recorded"} <span className="num">{formatDateTime(event.seen_at)}</span>
          </>
        ) : null}
        .
      </p>
    </li>
  );
}
