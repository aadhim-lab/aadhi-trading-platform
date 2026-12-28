"use client";

import type { Schemas } from "@aadhi/contracts";
import { SimulatedBadge } from "@/components/ui/badge";
import { Card, Stat } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Failure } from "@/components/ui/states";
import { formatDateTime, formatMoney, formatQuantity, formatSignedMoney } from "@/lib/format";
import { useContractPayoff } from "@/lib/queries";

type Point = Schemas["PayoffPoint"];

const WIDTH = 640;
const HEIGHT = 220;
const PAD = 16;

/** What one bought lot of a future or option comes to at its end. The server works it out; this only shows it. */
export function PayoffCard({ instrument }: { instrument: Schemas["Instrument"] }) {
  const contract = instrument.status === "ACTIVE" && (instrument.asset_class === "FUTURE" || instrument.asset_class === "OPTION");
  const payoff = useContractPayoff(instrument.instrument_id, contract);
  const data = payoff.data;
  const title = "What one lot comes to at its end";

  if (!contract) return null;
  if (payoff.isError) {
    return (
      <Card title={title}>
        <Failure error={payoff.error} onRetry={() => void payoff.refetch()} what="the result at the end" />
      </Card>
    );
  }
  if (!data) return null;
  if (!data.price || !data.units || !data.largest_loss || data.points.length === 0) {
    return (
      <Card title={title}>
        <p className="text-sm text-fg-muted">Nobody asks a current price for this contract, so there is no result to show. It returns with the next price.</p>
      </Card>
    );
  }

  const even = data.break_even;
  const columns: ReadonlyArray<Column<Point>> = [
    {
      key: "end",
      header: "If the market ends at",
      primary: true,
      cell: (point) => (
        <span className="num font-medium">
          {formatQuantity(point.underlying_price)}
          {point.underlying_price === even ? <span className="font-normal text-fg-muted"> (comes out even)</span> : null}
        </span>
      ),
    },
    { key: "worth", header: "The lot is worth", numeric: true, cell: (point) => formatMoney(point.worth) },
    { key: "result", header: "Gained or lost", numeric: true, cell: (point) => formatSignedMoney(point.result).text },
  ];
  return (
    <Card title={title} aside={data.simulated ? <SimulatedBadge /> : null}>
      <div className="space-y-4">
        <p className="text-sm">
          One lot is {formatQuantity(data.units)} units. This is for a lot bought at {formatQuantity(data.price)} per unit, the price asked at {formatDateTime(data.price_as_of!)}, and held to the
          end.
        </p>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-5">
          <Stat label="Largest loss" hint={instrument.asset_class === "FUTURE" ? "If the market falls to zero." : "All that was paid, if it ends worth nothing."}>
            <span className="num">{formatMoney(data.largest_loss)}</span>
          </Stat>
          <Stat label="Comes out even at" hint={even ? undefined : "It costs more than it can ever pay."}>
            <span className="num">{even ? formatQuantity(even) : "No end price"}</span>
          </Stat>
        </dl>
        <PayoffChart points={data.points} even={even} symbol={instrument.symbol} />
        <DataList caption="Result of one lot by end price" columns={columns} rows={data.points} rowKey={(point) => point.underlying_price} />
        <p className="text-xs text-fg-muted">
          Before charges and tax, which make every result worse. The end prices are examples, not a forecast. If you sell before the end, the price at that moment decides instead.
        </p>
        <SharingNotice text={data.sharing_notice} />
      </div>
    </Card>
  );
}

/** The table as a line. As in the other charts, amounts become ordinary numbers only to find a screen position. */
function PayoffChart({ points, even, symbol }: { points: readonly Point[]; even: string | null | undefined; symbol: string }) {
  if (points.length < 2) return null;
  const across = points.map((point) => Number(point.underlying_price));
  const up = points.map((point) => Number(point.result.amount));
  const [left, right] = [Math.min(...across), Math.max(...across)];
  const [low, high] = [Math.min(...up, 0), Math.max(...up, 0)];
  const x = (end: number) => PAD + ((end - left) / (right - left || 1)) * (WIDTH - PAD * 2);
  const y = (result: number) => PAD + ((high - result) / (high - low || 1)) * (HEIGHT - PAD * 2);
  const zero = y(0);
  const marked = even ? x(Number(even)) : null;
  const ends = [points[0]!, points[points.length - 1]!].map((point) => formatQuantity(point.underlying_price));
  return (
    <figure>
      <svg
        role="img"
        aria-label={`Gain or loss of one lot of ${symbol} at its end, for end prices from ${ends[0]} to ${ends[1]}. The table below has the figures.`}
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        className="h-auto w-full rounded-lg bg-subtle"
      >
        <line x1={PAD} x2={WIDTH - PAD} y1={zero} y2={zero} className="stroke-fg-muted" strokeDasharray="6 4" />
        <path d={points.map((_, index) => `${index === 0 ? "M" : "L"}${x(across[index]!).toFixed(1)} ${y(up[index]!).toFixed(1)}`).join("")} fill="none" className="stroke-accent-text" strokeWidth="2" strokeLinejoin="round" />
        {marked === null ? null : <circle cx={marked} cy={zero} r="4" className="fill-accent-text" />}
      </svg>
      <figcaption className="num mt-2 flex flex-wrap justify-between gap-x-4 text-xs text-fg-muted">
        <span>{ends[0]}</span>
        <span>Dashed line: no gain and no loss.{even ? ` Dot: comes out even at ${formatQuantity(even)}.` : ""}</span>
        <span>{ends[1]}</span>
      </figcaption>
    </figure>
  );
}
