"use client";

import type { MoneyWire } from "@aadhi/sdk";
import { Clock, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";
import { cn } from "@/lib/cn";
import { formatAge, formatDateTime, formatMoney, formatSignedMoney } from "@/lib/format";

export function MoneyText({ value, className }: { value: MoneyWire; className?: string | undefined }) {
  return <span className={cn("num", className)}>{formatMoney(value)}</span>;
}

const SIGN_CLASS = { gain: "text-positive", loss: "text-negative", flat: "text-fg" } as const;
const SIGN_WORD = { gain: "gain", loss: "loss", flat: "no change" } as const;

/**
 * Profit or loss. The sign is printed and the word is read out, so the meaning never
 * depends on telling red from green.
 */
export function PnlText({ value, className }: { value: MoneyWire; className?: string | undefined }) {
  const { text, sign } = formatSignedMoney(value);
  return (
    <span className={cn("num", SIGN_CLASS[sign], className)}>
      {text}
      <span className="sr-only"> ({SIGN_WORD[sign]})</span>
    </span>
  );
}

/** The current time, refreshed every `everyMs`. */
export function useNow(everyMs: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(timer);
  }, [everyMs]);
  return now;
}

/**
 * When the figures beside it were true. Turns into a warning once they are older than
 * `staleAfterMs`, so an old number is never mistaken for a current one.
 */
export function Freshness({ asOf, staleAfterMs = 60_000 }: { asOf: string; staleAfterMs?: number }) {
  const now = useNow(5_000);
  const stale = now - new Date(asOf).getTime() > staleAfterMs;
  const Icon = stale ? TriangleAlert : Clock;
  return (
    <time
      dateTime={asOf}
      title={formatDateTime(asOf)}
      className={cn("inline-flex items-center gap-1 text-xs", stale ? "font-semibold text-warning" : "text-fg-muted")}
    >
      <Icon aria-hidden="true" className="size-3.5" />
      {stale ? "Out of date, as of " : "As of "}
      {formatAge(asOf, now)}
    </time>
  );
}
