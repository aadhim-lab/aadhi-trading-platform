"use client";

import type { Schemas } from "@aadhi/contracts";
import { useId } from "react";
import { cn } from "@/lib/cn";

type Interval = Schemas["CandleInterval"];

const INTERVALS: ReadonlyArray<{ value: Interval; label: string }> = [
  { value: "1m", label: "1 min" },
  { value: "5m", label: "5 min" },
  { value: "15m", label: "15 min" },
  { value: "1h", label: "1 hour" },
  { value: "1d", label: "1 day" },
];

export function IntervalPicker({ value, onChange }: { value: Interval; onChange: (interval: Interval) => void }) {
  const name = useId();
  return (
    <fieldset>
      <legend className="sr-only">Candle length</legend>
      <div className="flex flex-wrap gap-1">
        {INTERVALS.map((item) => (
          <label
            key={item.value}
            className={cn(
              "flex min-h-11 cursor-pointer items-center rounded-md px-2.5 text-xs font-semibold sm:min-h-7",
              "has-focus-visible:outline-2 has-focus-visible:outline-accent-text",
              value === item.value ? "bg-accent-soft text-accent-text" : "text-fg-muted hover:bg-muted",
            )}
          >
            <input type="radio" name={name} className="sr-only" checked={value === item.value} onChange={() => onChange(item.value)} />
            {item.label}
          </label>
        ))}
      </div>
    </fieldset>
  );
}
