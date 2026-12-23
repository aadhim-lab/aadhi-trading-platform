"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState } from "react";
import { formatDateTime, formatQuantity } from "@/lib/format";

type Candle = Schemas["Candle"];

const WIDTH = 960;
const HEIGHT = 320;
const PAD = { top: 12, right: 72, bottom: 12, left: 8 };

/**
 * A candlestick chart drawn as SVG.
 *
 * Prices become screen positions here, and only here, as ordinary numbers: a pixel has no
 * need to be exact. Every figure a person reads (the read-out, the scale labels) is the
 * decimal string the server sent. Direction is shown by shape as well as colour: a rising
 * candle is hollow, a falling one is filled.
 */
export function CandleChart({ candles, label }: { candles: readonly Candle[]; label: string }) {
  const [active, setActive] = useState<number | null>(null);
  if (candles.length === 0) return null;

  const lows = candles.map((candle) => Number(candle.low));
  const highs = candles.map((candle) => Number(candle.high));
  const min = Math.min(...lows);
  const max = Math.max(...highs);
  const span = max - min || 1;
  const plotWidth = WIDTH - PAD.left - PAD.right;
  const plotHeight = HEIGHT - PAD.top - PAD.bottom;
  const step = plotWidth / candles.length;
  const body = Math.max(1, step * 0.64);
  const y = (price: number) => PAD.top + ((max - price) / span) * plotHeight;

  // Scale labels are real prices from the data: the highest high, the lowest low and the last close.
  const highest = candles[highs.indexOf(max)]!.high;
  const lowest = candles[lows.indexOf(min)]!.low;
  const last = candles[candles.length - 1]!;
  const shown = candles[active ?? candles.length - 1]!;
  const rising = (candle: Candle) => Number(candle.close) >= Number(candle.open);

  function move(delta: number) {
    setActive((current) => Math.min(candles.length - 1, Math.max(0, (current ?? candles.length - 1) + delta)));
  }

  return (
    <figure>
      <figcaption aria-live="polite" className="num mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-fg-muted">
        <span>{formatDateTime(shown.start)}</span>
        <span>
          Open <span className="font-semibold text-fg">{formatQuantity(shown.open)}</span>
        </span>
        <span>
          High <span className="font-semibold text-fg">{formatQuantity(shown.high)}</span>
        </span>
        <span>
          Low <span className="font-semibold text-fg">{formatQuantity(shown.low)}</span>
        </span>
        <span>
          Close <span className="font-semibold text-fg">{formatQuantity(shown.close)}</span>{" "}
          <span className={rising(shown) ? "text-positive" : "text-negative"}>{rising(shown) ? "▲ up" : "▼ down"}</span>
        </span>
        <span>
          Volume <span className="font-semibold text-fg">{formatQuantity(shown.volume)}</span>
        </span>
      </figcaption>
      <svg
        role="img"
        aria-label={`${label}. ${candles.length} candles. Use the left and right arrow keys to read each one.`}
        tabIndex={0}
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        preserveAspectRatio="none"
        className="h-64 w-full touch-pan-y rounded-lg bg-subtle sm:h-80"
        onKeyDown={(event) => {
          if (event.key === "ArrowLeft") move(-1);
          else if (event.key === "ArrowRight") move(1);
          else return;
          event.preventDefault();
        }}
        onPointerMove={(event) => {
          const box = event.currentTarget.getBoundingClientRect();
          const x = ((event.clientX - box.left) / box.width) * WIDTH - PAD.left;
          setActive(Math.min(candles.length - 1, Math.max(0, Math.floor(x / step))));
        }}
        onPointerLeave={() => setActive(null)}
      >
        {[highest, last.close, lowest].map((price, index) => (
          <g key={index}>
            <line
              x1={PAD.left}
              x2={WIDTH - PAD.right}
              y1={y(Number(price))}
              y2={y(Number(price))}
              className="stroke-line"
              strokeDasharray="4 4"
              vectorEffect="non-scaling-stroke"
            />
          </g>
        ))}
        {active !== null ? (
          <rect x={PAD.left + active * step} y={PAD.top} width={step} height={plotHeight} className="fill-muted" />
        ) : null}
        {candles.map((candle, index) => {
          const up = rising(candle);
          const center = PAD.left + index * step + step / 2;
          const top = y(Math.max(Number(candle.open), Number(candle.close)));
          const bottom = y(Math.min(Number(candle.open), Number(candle.close)));
          return (
            <g key={candle.start} className={up ? "stroke-positive" : "stroke-negative"}>
              <line x1={center} x2={center} y1={y(Number(candle.high))} y2={y(Number(candle.low))} vectorEffect="non-scaling-stroke" />
              <rect
                x={center - body / 2}
                y={top}
                width={body}
                height={Math.max(1, bottom - top)}
                className={up ? "fill-subtle" : "fill-negative"}
                vectorEffect="non-scaling-stroke"
              />
            </g>
          );
        })}
      </svg>
      <dl className="num mt-2 flex flex-wrap justify-between gap-x-4 gap-y-1 text-xs text-fg-muted">
        <div className="flex gap-1">
          <dt>Lowest shown</dt>
          <dd className="font-semibold text-fg">{formatQuantity(lowest)}</dd>
        </div>
        <div className="flex gap-1">
          <dt>Highest shown</dt>
          <dd className="font-semibold text-fg">{formatQuantity(highest)}</dd>
        </div>
      </dl>
    </figure>
  );
}
