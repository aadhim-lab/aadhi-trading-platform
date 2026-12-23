"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState } from "react";
import { formatDateTime, formatMoney } from "@/lib/format";

type Point = Schemas["EquityPoint"];

const WIDTH = 960;
const HEIGHT = 280;
const PAD = 12;

/**
 * Account value over a backtest, against buying and holding the same instruments.
 *
 * As in the candle chart, amounts become ordinary numbers only to find a screen position.
 * Every figure a person reads is the decimal text the server sent. The baseline is dashed as
 * well as grey, so the two lines can be told apart without colour.
 */
export function EquityChart({ points, currency, label }: { points: readonly Point[]; currency: string; label: string }) {
  const [active, setActive] = useState<number | null>(null);
  if (points.length < 2) return null;

  const equity = points.map((point) => Number(point.equity));
  const baseline = points.map((point) => (point.benchmark_equity ? Number(point.benchmark_equity) : null));
  const all = [...equity, ...baseline.filter((value): value is number => value !== null)];
  const min = all.reduce((a, b) => Math.min(a, b));
  const max = all.reduce((a, b) => Math.max(a, b));
  const x = (index: number) => PAD + (index / (points.length - 1)) * (WIDTH - PAD * 2);
  const y = (value: number) => PAD + ((max - value) / (max - min || 1)) * (HEIGHT - PAD * 2);
  const line = (values: ReadonlyArray<number | null>) =>
    values
      .map((value, index) => (value === null ? "" : `${index === 0 || values[index - 1] === null ? "M" : "L"}${x(index).toFixed(1)} ${y(value).toFixed(1)}`))
      .join("");
  const hasBaseline = baseline.some((value) => value !== null);
  const at = active ?? points.length - 1;
  const shown = points[at]!;
  const money = (amount: string) => formatMoney({ amount, currency });

  function move(delta: number) {
    setActive((current) => Math.min(points.length - 1, Math.max(0, (current ?? points.length - 1) + delta)));
  }

  return (
    <figure>
      <figcaption aria-live="polite" className="num mb-2 flex flex-wrap items-center gap-x-5 gap-y-1 text-xs text-fg-muted">
        <span>{formatDateTime(shown.at)}</span>
        <span className="flex items-center gap-1.5">
          <svg aria-hidden="true" viewBox="0 0 20 4" className="h-1 w-5">
            <line x1="0" x2="20" y1="2" y2="2" className="stroke-accent-text" strokeWidth="2" />
          </svg>
          This strategy <span className="font-semibold text-fg">{money(shown.equity)}</span>
        </span>
        {hasBaseline ? (
          <span className="flex items-center gap-1.5">
            <svg aria-hidden="true" viewBox="0 0 20 4" className="h-1 w-5">
              <line x1="0" x2="20" y1="2" y2="2" className="stroke-fg-muted" strokeWidth="2" strokeDasharray="5 3" />
            </svg>
            Buy and hold <span className="font-semibold text-fg">{shown.benchmark_equity ? money(shown.benchmark_equity) : "None"}</span>
          </span>
        ) : null}
      </figcaption>
      <svg
        role="img"
        aria-label={`${label}. ${points.length} points. Use the left and right arrow keys to read each one.`}
        tabIndex={0}
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        preserveAspectRatio="none"
        className="h-56 w-full touch-pan-y rounded-lg bg-subtle sm:h-72"
        onKeyDown={(event) => {
          if (event.key === "ArrowLeft") move(-1);
          else if (event.key === "ArrowRight") move(1);
          else return;
          event.preventDefault();
        }}
        onPointerMove={(event) => {
          const box = event.currentTarget.getBoundingClientRect();
          const share = (((event.clientX - box.left) / box.width) * WIDTH - PAD) / (WIDTH - PAD * 2);
          setActive(Math.min(points.length - 1, Math.max(0, Math.round(share * (points.length - 1)))));
        }}
        onPointerLeave={() => setActive(null)}
      >
        <line x1={PAD} x2={WIDTH - PAD} y1={y(equity[0]!)} y2={y(equity[0]!)} className="stroke-line" vectorEffect="non-scaling-stroke" />
        {active !== null ? <line x1={x(at)} x2={x(at)} y1={PAD} y2={HEIGHT - PAD} className="stroke-line-strong" vectorEffect="non-scaling-stroke" /> : null}
        {hasBaseline ? (
          <path d={line(baseline)} fill="none" className="stroke-fg-muted" strokeWidth="2" strokeDasharray="6 4" vectorEffect="non-scaling-stroke" />
        ) : null}
        <path d={line(equity)} fill="none" className="stroke-accent-text" strokeWidth="2" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
      </svg>
      <p className="num mt-2 flex flex-wrap justify-between gap-x-4 text-xs text-fg-muted">
        <span>{formatDateTime(points[0]!.at)}</span>
        <span>{formatDateTime(points[points.length - 1]!.at)}</span>
      </p>
    </figure>
  );
}
