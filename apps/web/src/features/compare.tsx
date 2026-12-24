"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { SimulatedBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { CandleChart } from "@/components/ui/candle-chart";
import { Card } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { copy } from "@/lib/copy";
import { formatDateTime } from "@/lib/format";
import { CHART_CANDLES, useCandleSeries } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";
import { IntervalPicker } from "./interval-picker";
import { TogetherCards } from "./market-context";
import { InstrumentPicker } from "./order-ticket";

/** The data service answers for this many instruments at once. */
export const MOST_COMPARED = 8;

/** Several instruments on one time axis. Each has its own price scale: the shapes compare, the heights do not. */
export function CompareScreen({ initial }: { initial: readonly string[] }) {
  const [ids, setIds] = useState<readonly string[]>(() => initial.slice(0, MOST_COMPARED));
  const [interval, setInterval] = useState<Schemas["CandleInterval"]>("15m");
  const [active, setActive] = useState<number | null>(null);
  const set = useCandleSeries(ids, interval);

  function choose(next: readonly string[]) {
    setIds(next);
    setActive(null);
    // In the address, so that a reload or a saved link shows the same charts.
    window.history.replaceState(null, "", next.length > 0 ? `/markets/compare?ids=${next.join(",")}` : "/markets/compare");
  }

  // Every moment at which any of them traded. A chart leaves a gap where its own market was closed.
  const axis = [...new Set(set.data?.series.flatMap((series) => series.items.map((candle) => candle.start)) ?? [])].sort().slice(-CHART_CANDLES);
  const onAxis = new Set(axis);

  return (
    <>
      <Link href="/markets" className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0">
        <ArrowLeft aria-hidden="true" className="size-4" />
        {copy.markets}
      </Link>
      <PageHeader title={copy.compare}>
        <span>The charts share one time axis. Each has its own price scale.</span>
      </PageHeader>
      <div className="space-y-4">
        <Card title="What to compare" aside={<IntervalPicker value={interval} onChange={(next) => { setInterval(next); setActive(null); }} />}>
          {ids.length < MOST_COMPARED ? (
            <InstrumentPicker onPick={(id) => { if (!ids.includes(id)) choose([...ids, id]); }} />
          ) : (
            <p className="text-sm text-fg-muted">Eight at most. Remove one to add another.</p>
          )}
        </Card>
        {ids.length === 0 ? (
          <Card>
            <Empty title="Nothing chosen yet">Add two or more instruments to see them one under the other.</Empty>
          </Card>
        ) : set.isError ? (
          <Card>
            <Failure error={set.error} onRetry={() => void set.refetch()} what="price history" />
          </Card>
        ) : (
          <div className="grid gap-4 xl:grid-cols-2">
            {ids.map((id) => {
              const series = set.data?.series.find((item) => item.instrument_id === id);
              const candles = series?.items.filter((candle) => onAxis.has(candle.start)) ?? [];
              return (
                <Card
                  key={id}
                  title={<InstrumentName id={id} />}
                  aside={
                    <>
                      {series?.simulated ? <SimulatedBadge /> : null}
                      <Button size="sm" variant="ghost" aria-label={`Remove chart ${ids.indexOf(id) + 1}`} onClick={() => choose(ids.filter((item) => item !== id))} icon={<X aria-hidden="true" className="size-4" />} />
                    </>
                  }
                >
                  {!series ? (
                    <Loading rows={4} label="Loading price history" />
                  ) : candles.length === 0 ? (
                    <Empty title="No price history for this period">The market may have been closed. Try a longer candle.</Empty>
                  ) : (
                    <>
                      <CandleChart candles={candles} label="Price history" axis={axis} active={active} onActive={setActive} />
                      <SharingNotice text={series.sharing_notice} className="mt-3" />
                    </>
                  )}
                </Card>
              );
            })}
          </div>
        )}
        {ids.length > 0 && axis.length > 0 ? (
          <p className="text-xs text-fg-muted">
            From <span className="num">{formatDateTime(axis[0]!)}</span> to <span className="num">{formatDateTime(axis[axis.length - 1]!)}</span>. Point at one chart to read the same moment in all of them.
          </p>
        ) : null}
        {ids.length > 0 ? <TogetherCards instrumentIds={ids} interval={interval} /> : null}
      </div>
    </>
  );
}
