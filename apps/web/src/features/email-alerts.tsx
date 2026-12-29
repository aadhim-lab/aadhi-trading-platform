"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState, type FormEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { CheckboxField, TextField } from "@/components/ui/field";
import { Failure, FormError, Loading } from "@/components/ui/states";
import { isProblem, useIdempotencyKey } from "@/lib/api";
import { useConfirmEmail, useEmailAlerts, useSendEmailCode, useSetEmailAlerts } from "@/lib/queries";

type Kind = Exclude<keyof Schemas["EmailAlertsChoice"], "time_zone">;

const KINDS: readonly { kind: Kind; label: string }[] = [
  { kind: "bot_stopped", label: "A bot stopped by itself" },
  { kind: "loss_limit", label: "An account reached a loss limit or paused" },
  { kind: "price_reached", label: "One of my price alerts was reached" },
  { kind: "daily_summary", label: "A summary of the day before, every morning at 8:00" },
];

const zoneHere = () => Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

/** Off until the person switches a kind on and confirms their address with a code. */
export function EmailAlertsCard() {
  const alerts = useEmailAlerts();
  const save = useSetEmailAlerts();
  const { keyFor, reset } = useIdempotencyKey();
  const data = alerts.data;
  const wanted = data ? KINDS.some(({ kind }) => data[kind]) : false;

  function choose(now: Schemas["EmailAlerts"], change: Partial<Schemas["EmailAlertsChoice"]>) {
    const body = {
      bot_stopped: now.bot_stopped,
      loss_limit: now.loss_limit,
      price_reached: now.price_reached,
      daily_summary: now.daily_summary,
      // A summary keeps its clock until the person changes it, also when they travel.
      time_zone: now.daily_summary ? now.time_zone : zoneHere(),
      ...change,
    };
    save.mutate({ body, key: keyFor(body) }, { onSuccess: reset });
  }

  return (
    <Card title="Alerts by email" aside={data?.confirmed && wanted ? <Badge tone="positive">On</Badge> : null}>
      {alerts.isPending ? (
        <Loading label="Loading your choice" />
      ) : alerts.isError ? (
        <Failure error={alerts.error} onRetry={() => void alerts.refetch()} what="your choice" />
      ) : !alerts.data.available && !wanted ? (
        <p className="text-sm text-fg-muted">
          Alerts by email are not available yet. The bell at the top shows everything that needs you.
        </p>
      ) : (
        <div className="space-y-3">
          <p className="text-sm">
            Send to <span className="font-medium break-all">{alerts.data.address}</span>
          </p>
          {KINDS.map(({ kind, label }) => (
            <CheckboxField
              key={kind}
              label={label}
              checked={alerts.data[kind]}
              disabled={save.isPending}
              onChange={(event) => choose(alerts.data, { [kind]: event.target.checked })}
            />
          ))}
          {alerts.data.daily_summary ? <SummaryZone now={alerts.data} busy={save.isPending} choose={choose} /> : null}
          <FormError error={save.error} />
          {!alerts.data.available ? (
            <p className="text-sm text-warning">Emails are paused at the moment. The bell at the top shows everything.</p>
          ) : wanted && !alerts.data.confirmed ? (
            <ConfirmAddress />
          ) : null}
          <p className="text-xs text-fg-muted">{alerts.data.notice}</p>
        </div>
      )}
    </Card>
  );
}

/** Says whose eight o'clock it is, and offers this device's when the two differ. */
function SummaryZone({
  now,
  busy,
  choose,
}: {
  now: Schemas["EmailAlerts"];
  busy: boolean;
  choose: (now: Schemas["EmailAlerts"], change: Partial<Schemas["EmailAlertsChoice"]>) => void;
}) {
  const here = zoneHere();
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
      <span>Your morning is that of {now.time_zone}.</span>
      {here === now.time_zone ? null : (
        <Button size="sm" busy={busy} onClick={() => choose(now, { time_zone: here })}>
          Use {here}
        </Button>
      )}
    </div>
  );
}

function ConfirmAddress() {
  const send = useSendEmailCode();
  const confirm = useConfirmEmail();
  const sendKey = useIdempotencyKey();
  const confirmKey = useIdempotencyKey();
  const [code, setCode] = useState("");

  function submit(event: FormEvent) {
    event.preventDefault();
    confirm.mutate({ code, key: confirmKey.keyFor({ code }) }, { onSettled: confirmKey.reset });
  }

  return (
    <div className="space-y-3 rounded-lg border border-line-strong p-3">
      <p className="text-sm">
        {send.isSuccess
          ? "We sent you a six-digit code. It works for 15 minutes. Look in your spam folder if it does not arrive."
          : "Nothing is sent yet. First confirm that this address is yours."}
      </p>
      {send.isSuccess ? (
        <form onSubmit={submit} className="space-y-3">
          <TextField
            label="Code from the email"
            name="email-code"
            inputMode="numeric"
            autoComplete="one-time-code"
            pattern="[0-9]{6}"
            maxLength={6}
            required
            value={code}
            error={
              isProblem(confirm.error, "VALIDATION_FAILED")
                ? "This code is wrong or has expired. Check it, or ask for a new one."
                : undefined
            }
            onChange={(event) => setCode(event.target.value.replaceAll(/\D/g, ""))}
          />
          {isProblem(confirm.error, "VALIDATION_FAILED") ? null : <FormError error={confirm.error} />}
          <Button type="submit" variant="primary" busy={confirm.isPending} disabled={code.length !== 6}>
            Confirm
          </Button>
        </form>
      ) : null}
      {isProblem(send.error, "RATE_LIMITED") ? (
        <p role="alert" className="text-sm text-warning">
          You asked for a code a short while ago. Wait a minute; after three codes, an hour.
        </p>
      ) : (
        <FormError error={send.error} />
      )}
      <Button
        size="sm"
        busy={send.isPending}
        onClick={() => send.mutate({ key: sendKey.keyFor({ send: "code" }) }, { onSettled: sendKey.reset })}
      >
        {send.isSuccess ? "Send a new code" : "Send me a code"}
      </Button>
    </div>
  );
}
