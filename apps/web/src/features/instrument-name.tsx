"use client";

import { shorten } from "@/lib/format";
import { useInstrument } from "@/lib/queries";

/** The instrument's symbol and venue once known; its ID until then, or if it cannot be read. */
export function InstrumentName({ id }: { id: string }) {
  const instrument = useInstrument(id);
  if (!instrument.data) {
    return (
      <span className="num" title={id}>
        {shorten(id)}
      </span>
    );
  }
  return (
    <span title={instrument.data.name ?? id}>
      <span className="font-medium">{instrument.data.symbol}</span>{" "}
      <span className="text-xs text-fg-muted">{instrument.data.venue}</span>
    </span>
  );
}
