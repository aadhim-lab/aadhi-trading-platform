"use client";

import type { Schemas } from "@aadhi/contracts";
import { Badge } from "@/components/ui/badge";
import { Card, Stat } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { formatDay, formatDateTime, formatPercent } from "@/lib/format";
import { usePriceGapWatch } from "@/lib/queries";

type Way = Schemas["PriceGapWay"];
type Seen = Schemas["PriceGapSeen"];

const VENUE: Record<string, string> = { COINDCX: "CoinDCX" };
const VERDICT: Record<Schemas["PriceGapPick"]["verdict"], string> = {
  TOO_EARLY: "Too early to say",
  NOT_SEEN_AGAIN: "Not seen again",
  SEEN_TOO_RARELY: "Seen too rarely",
  DID_NOT_HOLD_UP: "Did not hold up",
  HELD_UP_SO_FAR: "Held up so far",
};

const leg = (currency: Way["buy_currency"], venue: string) => `${currency === "USDT" ? "through USDT" : "in rupees"} on ${VENUE[venue] ?? venue}`;

/** One way round in words, for example "SOL: buy through USDT on CoinDCX, sell in rupees on CoinDCX". */
export function wayText(way: Way): string {
  return `${way.coin}: buy ${leg(way.buy_currency, way.buy_venue)}, sell ${leg(way.sell_currency, way.sell_venue)}`;
}

const keyOf = (way: Way) => Object.values(way).join("-");
const percent = (value: string | null | undefined) => (value == null ? "Not known" : formatPercent(value));

const NOW: Column<Seen>[] = [
  { key: "way", header: "Way round", primary: true, cell: (row) => wayText(row.way) },
  { key: "gap", header: "Gap", numeric: true, cell: (row) => percent(row.gap_pct) },
  { key: "costs", header: "Costs", numeric: true, cell: (row) => percent(row.costs_pct) },
  { key: "net", header: "Would be left", numeric: true, cell: (row) => percent(row.net_pct) },
];

const PICKS: Column<Schemas["PriceGapPick"]>[] = [
  { key: "way", header: "Way round", primary: true, cell: (row) => wayText(row.way) },
  { key: "picked", header: "Picked", cell: (row) => <span className="num">{formatDateTime(row.picked_at)}</span> },
  { key: "days", header: "Days since", numeric: true, cell: (row) => row.days_since },
  { key: "tries", header: "Tries", numeric: true, cell: (row) => row.tries },
  { key: "average", header: "Left on average", numeric: true, cell: (row) => (row.tries === 0 ? "None yet" : percent(row.average_net_pct)) },
  { key: "verdict", header: "On new days", cell: (row) => VERDICT[row.verdict] },
];

const DAYS: Column<Schemas["PriceGapDay"]>[] = [
  { key: "date", header: "Day", primary: true, cell: (row) => <span className="num">{formatDay(row.date)}</span> },
  { key: "looks", header: "Looks", numeric: true, cell: (row) => row.looks },
  { key: "left", header: "With something left", numeric: true, cell: (row) => row.looks_with_something_left },
  { key: "best", header: "Best moment", cell: (row) => (row.best ? `${percent(row.best.net_pct)}, ${wayText(row.best.way)}` : "None") },
];

/** What the watch on real price gaps found. Nothing at all for a workspace that may not see it. */
export function PriceGapWatchCard() {
  const watch = usePriceGapWatch();
  const data = watch.data;
  if (!data?.available) return null;
  return (
    <Card title="Real price gaps, watched only" aside={<Badge>No orders</Badge>} className="mt-4">
      {data.looks === 0 ? (
        <p className="text-sm text-fg-muted">The watch has just begun. It looks about once a minute.</p>
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
            <Stat label="Looks">{data.looks}</Stat>
            <Stat label="Ways round compared">{data.days[0]?.ways ?? 0}</Stat>
            <Stat label="Must be left to be picked">{percent(data.asked_pct)}</Stat>
            <Stat label="Last look">{data.as_of ? <span className="num">{formatDateTime(data.as_of)}</span> : "None"}</Stat>
          </dl>
          <h3 className="mt-5 mb-1 text-sm font-semibold">Picked, and judged on new days</h3>
          {data.picks.length === 0 ? (
            <p className="text-sm text-fg-muted">None so far. No way round left enough after costs at two looks in a row.</p>
          ) : (
            <DataList caption="Picked ways round" columns={PICKS} rows={data.picks} rowKey={(row) => keyOf(row.way)} />
          )}
          {data.removed_picks > 0 ? <p className="mt-2 text-sm text-fg-muted">{data.removed_picks} more were picked earlier and removed to make room. None of them held up.</p> : null}
          {data.picks_full ? <p className="mt-2 text-sm text-fg-muted">The list is full, so nothing new is picked until one on it is finished.</p> : null}
          <h3 className="mt-5 mb-1 text-sm font-semibold">Best at the last look</h3>
          <DataList caption="Best ways round at the last look" columns={NOW} rows={data.best_now} rowKey={(row) => keyOf(row.way)} />
          <h3 className="mt-5 mb-1 text-sm font-semibold">Day by day</h3>
          <DataList caption="Days" columns={DAYS} rows={data.days} rowKey={(row) => row.date} />
        </>
      )}
      <p className="mt-3 text-sm text-fg-muted">{data.statement}</p>
      <SharingNotice text={data.sharing_notice} className="mt-2" />
    </Card>
  );
}
