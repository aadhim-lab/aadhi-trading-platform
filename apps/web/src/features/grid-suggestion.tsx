"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { TextField } from "@/components/ui/field";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { FormError } from "@/components/ui/states";
import { isPositiveDecimal, plainDecimal } from "@/lib/format";
import { useSuggestGridRange } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";
import { IntervalPicker } from "./interval-picker";
import { InstrumentPicker } from "./order-ticket";

type Grid = Schemas["GridSuggestionParams"];

/**
 * Fills in a grid's four values from past prices and costs, when the author asks for it.
 * The service works them out by fixed rules; this only shows its answer, with the service's
 * own sentence that it is no forecast, and copies the values into the form on request.
 */
export function GridSuggestion({
  assetClasses,
  money,
  onUse,
}: {
  assetClasses: ReadonlyArray<Schemas["AssetClass"]> | undefined;
  /** The money the goal names, offered as the money of the grid. */
  money: string;
  onUse: (grid: Grid) => void;
}) {
  const [instrumentId, setInstrumentId] = useState<string | null>(null);
  const [interval, setInterval] = useState<Schemas["CandleInterval"]>("1d");
  const [typed, setTyped] = useState<string | null>(null);
  const suggest = useSuggestGridRange();
  const amount = plainDecimal(typed ?? money);
  // An answer is shown only while it still answers what the fields say now. The money can
  // change from outside, when the author changes the money of the goal.
  const asked = suggest.variables;
  const found = asked && asked.instrument_id === instrumentId && asked.interval === interval && asked.amount === amount ? suggest.data : undefined;
  return (
    <fieldset className="space-y-3 rounded-lg border border-line p-3">
      <legend className="px-1 text-sm font-medium">Suggest the range from past prices</legend>
      <p className="text-xs text-fg-muted">
        Optional. Takes the lowest and highest price of the latest 120 candles and the most levels whose steps are at least twice what a buy and a
        sell cost. You can change every value afterwards.
      </p>
      {instrumentId ? (
        <div className="flex items-start justify-between gap-3 text-sm">
          <InstrumentName id={instrumentId} />
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              setInstrumentId(null);
              suggest.reset();
            }}
          >
            Change
          </Button>
        </div>
      ) : (
        <InstrumentPicker assetClasses={assetClasses} onPick={setInstrumentId} />
      )}
      <IntervalPicker
        value={interval}
        onChange={(next) => {
          setInterval(next);
          suggest.reset();
        }}
      />
      <TextField
        label="Money for the whole grid"
        hint="In the currency the instrument is priced in."
        inputMode="decimal"
        autoComplete="off"
        value={typed ?? money}
        onChange={(event) => {
          setTyped(event.target.value);
          suggest.reset();
        }}
      />
      <Button
        variant="secondary"
        disabled={!instrumentId || !isPositiveDecimal(amount) || suggest.isPending}
        onClick={() => (instrumentId ? suggest.mutate({ instrument_id: instrumentId, interval, amount }) : undefined)}
      >
        {suggest.isPending ? "Working it out" : "Suggest a range"}
      </Button>
      {suggest.error ? <FormError error={suggest.error} /> : null}
      {found ? (
        <div className="space-y-2 rounded-lg bg-muted p-3 text-sm" role="status">
          {found.suggested && found.grid ? (
            <>
              <p>
                From {found.bars} candles: {found.grid.lower} to {found.grid.upper} {found.currency}, {found.grid.levels} levels,{" "}
                {found.grid.order_amount} {found.currency} at each level.
              </p>
              <p>
                One step is {found.lowest_step_pct}% to {found.highest_step_pct}% of the price. A buy and a sell cost about{" "}
                {found.round_trip_cost_pct}% in fees and taxes.
              </p>
              <p className="text-xs text-fg-muted">
                The levels use all of this money. Fees and taxes come on top, so give a bot that runs this grid a little more than{" "}
                {amount} {found.currency}, or its last level is bought smaller or left out.
              </p>
              <Button size="sm" onClick={() => onUse(found.grid!)}>
                Use these values
              </Button>
            </>
          ) : (
            <p>No range is suggested. {found.message}</p>
          )}
          <p className="text-xs text-fg-muted">{found.statement}</p>
          <SharingNotice text={found.sharing_notice} />
        </div>
      ) : null}
    </fieldset>
  );
}
