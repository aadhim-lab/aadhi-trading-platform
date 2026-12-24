"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState, type FormEvent } from "react";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField, TextField } from "@/components/ui/field";
import { Failure, FormError, Loading } from "@/components/ui/states";
import { isProblem, useIdempotencyKey } from "@/lib/api";
import { CORPORATE_ACTION } from "@/lib/copy";
import { formatDateTime, formatDay, formatQuantity, isPositiveDecimal } from "@/lib/format";
import { useChangeCorporateAction, useCorporateActions, type CorporateActionChange } from "@/lib/queries";

type Action = Schemas["CorporateAction"];
type Instrument = Schemas["Instrument"];

const SHOWN = 5;

function effect(action: Action): string {
  if (action.type === "DIVIDEND") return action.cash_per_share ? `${formatQuantity(action.cash_per_share)} ${action.currency} for each share` : "Amount not known";
  if (action.type === "BONUS") return `${action.ratio_new} free for every ${action.ratio_old} held`;
  return `${action.ratio_old} became ${action.ratio_new}`;
}

/** Splits, bonus shares and dividends. For NSE and BSE only what people in the workspace recorded. */
export function CorporateActionsCard({ instrument }: { instrument: Instrument }) {
  const actions = useCorporateActions(instrument.instrument_id);
  const [adding, setAdding] = useState(false);
  const [all, setAll] = useState(false);
  const recordable = instrument.data_source === "USER_HISTORY";
  const rows = (actions.data ?? []).toReversed();
  // A coin or a pair has none, so its page does not speak of them.
  if (!recordable && !actions.isError && rows.length === 0) return null;
  return (
    <Card
      title="Splits, bonus shares and dividends"
      aside={
        recordable && !adding ? (
          <Button size="sm" onClick={() => setAdding(true)}>
            Record one
          </Button>
        ) : null
      }
    >
      {recordable ? (
        <p className="mb-3 text-sm text-fg-muted">
          Only what people in your workspace recorded from their own statements. It is not an exchange feed and may be incomplete. A record
          counts in every account of your workspace that held this before the ex-date.
        </p>
      ) : null}
      {adding ? <RecordForm instrument={instrument} onDone={() => setAdding(false)} /> : null}
      {actions.isPending ? (
        <Loading rows={2} label="Loading corporate actions" />
      ) : actions.isError ? (
        <Failure error={actions.error} onRetry={() => void actions.refetch()} what="corporate actions" />
      ) : rows.length === 0 ? (
        <p className="text-sm">Nothing recorded yet.</p>
      ) : (
        <ul aria-label="Corporate actions" className="divide-y divide-line">
          {(all ? rows : rows.slice(0, SHOWN)).map((action) => (
            <Row key={action.corporate_action_id} action={action} />
          ))}
        </ul>
      )}
      {!all && rows.length > SHOWN ? (
        <Button size="sm" variant="ghost" className="mt-2" onClick={() => setAll(true)}>
          Show all {rows.length}
        </Button>
      ) : null}
    </Card>
  );
}

function Row({ action }: { action: Action }) {
  const [asking, setAsking] = useState(false);
  const change = useChangeCorporateAction(action.instrument_id);
  const { keyFor } = useIdempotencyKey();
  const body: CorporateActionChange = { kind: "remove", id: action.corporate_action_id };
  return (
    <li className="space-y-1 py-3 text-sm first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="font-medium">{CORPORATE_ACTION[action.type]}</span>
        <span className="num">{effect(action)}</span>
        {action.simulated ? <SimulatedBadge /> : null}
        {action.origin === "USER_RECORDED" ? <Badge>Recorded by hand</Badge> : null}
        {action.origin === "USER_RECORDED" && !asking ? (
          <Button size="sm" variant="ghost" className="ml-auto" aria-label={`Remove ${CORPORATE_ACTION[action.type]} of ${formatDay(action.ex_date)}`} onClick={() => setAsking(true)}>
            Remove
          </Button>
        ) : null}
      </div>
      <p className="text-xs text-fg-muted">
        From <span className="num">{formatDay(action.ex_date)}</span>
        {action.recorded_at ? (
          <>
            , recorded <span className="num">{formatDateTime(action.recorded_at)}</span>
          </>
        ) : null}
        {action.note ? `. ${action.note}` : ""}
      </p>
      {asking ? (
        <div className="flex flex-wrap items-center gap-2">
          <span>Remove this record? Accounts go back to how they were without it.</span>
          <Button size="sm" variant="danger" busy={change.isPending} onClick={() => change.mutate({ change: body, key: keyFor(body) })}>
            Remove record
          </Button>
          <Button size="sm" onClick={() => setAsking(false)}>
            Keep it
          </Button>
        </div>
      ) : null}
      {isProblem(change.error, "NOT_FOUND") ? (
        <p role="alert" className="text-sm text-warning">
          Only the person who recorded this can remove it.
        </p>
      ) : (
        <FormError error={change.error} />
      )}
    </li>
  );
}

const WHOLE = /^[1-9]\d{0,3}$|^10000$/;

/** Takes one split, bonus issue or dividend from the person's own statement. */
export function RecordForm({ instrument, onDone, onSaved = onDone }: { instrument: Instrument; onDone: () => void; onSaved?: () => void }) {
  const [type, setType] = useState<Action["type"]>("DIVIDEND");
  const [exDate, setExDate] = useState("");
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");
  const [cash, setCash] = useState("");
  const [note, setNote] = useState("");
  const change = useChangeCorporateAction(instrument.instrument_id);
  const { keyFor } = useIdempotencyKey();
  const dividend = type === "DIVIDEND";
  const ready = exDate !== "" && (dividend ? isPositiveDecimal(cash) : WHOLE.test(before) && WHOLE.test(after) && !(type === "SPLIT" && before === after));

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    const body: CorporateActionChange = {
      kind: "record",
      body: {
        instrument_id: instrument.instrument_id,
        type,
        ex_date: exDate,
        ...(dividend ? { cash_per_share: cash } : { ratio_old: Number(before), ratio_new: Number(after) }),
        ...(note.trim() ? { note: note.trim() } : {}),
      },
    };
    change.mutate({ change: body, key: keyFor(body) }, { onSuccess: onSaved });
  }

  return (
    <form onSubmit={submit} noValidate className="mb-4 space-y-3 border-b border-line pb-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <SelectField label="What happened" value={type} onChange={(event) => setType(event.target.value as Action["type"])}>
          {(Object.keys(CORPORATE_ACTION) as Action["type"][]).map((item) => (
            <option key={item} value={item}>
              {CORPORATE_ACTION[item]}
            </option>
          ))}
        </SelectField>
        <TextField label="Ex-date" type="date" hint="The first day it traded without this. Your contract note or the company's notice shows it." value={exDate} onChange={(event) => setExDate(event.target.value)} />
        {dividend ? (
          <TextField label={`Amount for each share (${instrument.quote_currency})`} inputMode="decimal" value={cash} onChange={(event) => setCash(event.target.value.trim())} />
        ) : (
          <>
            <TextField label={type === "BONUS" ? "For every this many shares held" : "This many shares before"} inputMode="numeric" value={before} onChange={(event) => setBefore(event.target.value.trim())} />
            <TextField label={type === "BONUS" ? "This many free shares" : "Became this many"} inputMode="numeric" value={after} onChange={(event) => setAfter(event.target.value.trim())} />
          </>
        )}
        <TextField label="Note (optional)" maxLength={140} value={note} onChange={(event) => setNote(event.target.value)} />
      </div>
      <FormError error={change.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Cancel</Button>
        <Button type="submit" variant="primary" busy={change.isPending} disabled={!ready}>
          Save record
        </Button>
      </div>
    </form>
  );
}
