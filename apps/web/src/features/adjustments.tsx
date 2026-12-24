"use client";

import type { Schemas } from "@aadhi/contracts";
import Link from "next/link";
import { useState } from "react";
import { SimulatedBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField } from "@/components/ui/field";
import { MoneyText } from "@/components/ui/money";
import { Failure, Loading } from "@/components/ui/states";
import { CORPORATE_ACTION } from "@/lib/copy";
import { formatDay, formatQuantity } from "@/lib/format";
import { useInstrument, usePositions } from "@/lib/queries";
import { RecordForm } from "./corporate-actions";
import { InstrumentName } from "./instrument-name";

type Position = Schemas["Position"];
type Adjustment = Schemas["PositionAdjustment"];

const isZero = (decimal: string) => /^-?0*\.?0*$/.test(decimal);

/** The amount without its sign, because "received" or "owed" beside it says the same. */
function Cash({ value }: { value: Schemas["Money"] }) {
  const owed = value.amount.startsWith("-");
  return (
    <>
      <MoneyText value={owed ? { ...value, amount: value.amount.slice(1) } : value} /> {owed ? "owed" : "received"}
    </>
  );
}

/** What splits, bonus shares and dividends did to the account, as the ledger booked them. */
export function AdjustmentsCard({ accountId, imported }: { accountId: string; imported: boolean }) {
  // An instrument sold since then still paid its dividends, so closed positions count too.
  const positions = usePositions(accountId, true);
  const [recording, setRecording] = useState(false);
  const [saved, setSaved] = useState(false);
  const all = positions.data?.pages.flatMap((page) => page.items) ?? [];
  const adjusted = all.filter((position) => (position.adjustments?.length ?? 0) > 0);
  const recordable = imported && all.length > 0;
  if (!positions.isError && !positions.hasNextPage && !recordable && adjusted.length === 0) return null;
  return (
    <Card
      title="Splits, bonus shares and dividends"
      aside={
        recordable && !recording ? (
          <Button
            size="sm"
            onClick={() => {
              setSaved(false);
              setRecording(true);
            }}
          >
            Record one
          </Button>
        ) : null
      }
    >
      {recordable ? (
        <p className="mb-3 text-sm text-fg-muted">
          A tradebook does not list these. Record them from your own statements, so that quantities are right. They are not checked against an
          exchange.
        </p>
      ) : null}
      {recording ? (
        <Record
          positions={all}
          onDone={() => setRecording(false)}
          onSaved={() => {
            setRecording(false);
            setSaved(true);
          }}
        />
      ) : null}
      <p role="status" className={saved ? "mb-3 text-sm" : "sr-only"}>
        {saved ? "Saved. It appears below in a few seconds if the account held the shares before the ex-date. A later ex-date counts from that day." : ""}
      </p>
      {positions.isPending ? (
        <Loading rows={2} label="Loading splits and dividends" />
      ) : positions.isError ? (
        <Failure error={positions.error} onRetry={() => void positions.refetch()} what="splits and dividends" />
      ) : adjusted.length === 0 ? (
        <p className="text-sm">None counted in this account yet.</p>
      ) : (
        <ul aria-label="Splits, bonus shares and dividends counted" className="divide-y divide-line">
          {adjusted.map((position) => (
            <Adjusted key={position.instrument_id} position={position} />
          ))}
        </ul>
      )}
      {positions.hasNextPage ? (
        <Button size="sm" variant="ghost" className="mt-2" busy={positions.isFetchingNextPage} onClick={() => void positions.fetchNextPage()}>
          Look through more positions
        </Button>
      ) : null}
    </Card>
  );
}

function Adjusted({ position }: { position: Position }) {
  return (
    <li className="space-y-2 py-3 text-sm first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Link href={`/markets/${position.instrument_id}`} className="text-accent-text hover:underline">
          <InstrumentName id={position.instrument_id} />
        </Link>
        {position.simulated ? <SimulatedBadge /> : null}
        {position.dividends && !isZero(position.dividends.amount) ? (
          <span className="sm:ml-auto">
            Dividends before tax: <Cash value={position.dividends} />
          </span>
        ) : null}
      </div>
      <ul className="space-y-1">
        {(position.adjustments ?? []).toReversed().map((adjustment) => (
          <li key={adjustment.corporate_action_id}>
            <span className="num text-fg-muted">{formatDay(adjustment.ex_date)}</span> <Effect adjustment={adjustment} />
          </li>
        ))}
      </ul>
    </li>
  );
}

function Effect({ adjustment }: { adjustment: Adjustment }) {
  const { type, cash, quantity_before: before, quantity_after: after, fraction_not_carried: fraction } = adjustment;
  return (
    <>
      <span className="font-medium">{CORPORATE_ACTION[type]}</span>:{" "}
      {cash ? (
        <>
          <Cash value={cash} /> on <span className="num">{formatQuantity(before)}</span> held
        </>
      ) : (
        <>
          quantity went from <span className="num">{formatQuantity(before)}</span> to <span className="num">{formatQuantity(after)}</span>
          {isZero(fraction) ? null : (
            <span className="text-fg-muted">
              . <span className="num">{formatQuantity(fraction.replace(/(\.\d*?)0+$/, "$1"))}</span> of a share was left over. Companies pay cash for that, and the amount is not
              known here.
            </span>
          )}
        </>
      )}
    </>
  );
}

function InstrumentOption({ id }: { id: string }) {
  const instrument = useInstrument(id);
  return <option value={id}>{instrument.data ? `${instrument.data.symbol} (${instrument.data.venue})` : id}</option>;
}

function Record({ positions, onDone, onSaved }: { positions: readonly Position[]; onDone: () => void; onSaved: () => void }) {
  const [chosen, setChosen] = useState(positions[0]?.instrument_id ?? "");
  const instrument = useInstrument(chosen);
  return (
    <div className="space-y-3">
      <SelectField label="Instrument" value={chosen} onChange={(event) => setChosen(event.target.value)}>
        {positions.map((position) => (
          <InstrumentOption key={position.instrument_id} id={position.instrument_id} />
        ))}
      </SelectField>
      {instrument.data ? (
        <RecordForm key={chosen} instrument={instrument.data} onDone={onDone} onSaved={onSaved} />
      ) : instrument.isError ? (
        <Failure error={instrument.error} onRetry={() => void instrument.refetch()} what="this instrument" />
      ) : (
        <Loading rows={2} label="Loading the instrument" />
      )}
    </div>
  );
}
