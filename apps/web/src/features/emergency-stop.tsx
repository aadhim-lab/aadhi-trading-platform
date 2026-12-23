"use client";

import type { Schemas } from "@aadhi/contracts";
import { OctagonX } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { CheckboxField, SelectField, TextAreaField } from "@/components/ui/field";
import { FormError } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { copy } from "@/lib/copy";
import { canSetLimits } from "@/lib/roles";
import { useCreateHalt, useMe } from "@/lib/queries";

/**
 * The emergency stop. It is in the header of every signed-in screen, on every screen size,
 * and is never hidden behind a plan or a feature switch.
 */
export function EmergencyStopButton({ compact = false }: { compact?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button
        variant="danger"
        size="sm"
        onClick={() => setOpen(true)}
        icon={<OctagonX aria-hidden="true" className="size-4" />}
        aria-label={compact ? copy.emergencyStop : undefined}
      >
        {compact ? (
          <>
            <span className="sm:hidden">Stop</span>
            <span className="hidden sm:inline">{copy.emergencyStop}</span>
          </>
        ) : (
          copy.emergencyStop
        )}
      </Button>
      <Dialog open={open} onClose={() => setOpen(false)} title={copy.emergencyStop} tone="danger">
        <EmergencyStopForm onDone={() => setOpen(false)} />
      </Dialog>
    </>
  );
}

function EmergencyStopForm({ onDone }: { onDone: () => void }) {
  const { account } = useAccount();
  const me = useMe();
  // Only an administrator or risk officer may stop the whole workspace. Anyone else is offered
  // what they can stop, so the first press works. While roles are unknown, both are offered.
  const wholeWorkspace = !me.data || canSetLimits(me.data.membership.roles);
  const [chosen, setChosen] = useState<"TENANT" | "ACCOUNT" | null>(null);
  const scope = wholeWorkspace ? (chosen ?? "TENANT") : "ACCOUNT";
  const [reason, setReason] = useState("");
  const [cancelOrders, setCancelOrders] = useState(true);
  const [stopped, setStopped] = useState<Schemas["Halt"] | null>(null);
  const halt = useCreateHalt();
  const { keyFor, reset } = useIdempotencyKey();

  function submit(event: FormEvent) {
    event.preventDefault();
    const body: Schemas["HaltCreate"] = {
      scope,
      ...(scope === "ACCOUNT" && account ? { scope_id: account.account_id } : {}),
      reason: reason.trim(),
      cancel_open_orders: cancelOrders,
    };
    halt.mutate(
      { body, key: keyFor(body) },
      {
        onSuccess(result) {
          reset();
          setStopped(result);
        },
      },
    );
  }

  if (!wholeWorkspace && !account) {
    return <p className="text-sm">There is no account to stop. Only an administrator or risk officer can stop the whole workspace.</p>;
  }

  if (stopped) {
    return (
      <div className="space-y-4">
        <p role="status" className="text-sm font-semibold">
          Stopped. No new orders will be accepted in this scope.
        </p>
        <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-sm">
          <dt className="text-fg-muted">Open orders when stopped</dt>
          <dd className="num text-right">{stopped.open_orders_at_halt}</dd>
          <dt className="text-fg-muted">Cancel requests sent</dt>
          <dd className="num text-right">{stopped.cancel_requests_sent}</dd>
        </dl>
        {stopped.unresolved_exposure ? (
          <p className="rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">
            Some orders are still open or their outcome is not known yet. Stopping does not close positions. Check
            the Risk screen.
          </p>
        ) : null}
        <p className="text-sm text-fg-muted">
          Trading stays stopped until someone resumes it on the Risk screen with a recorded reason.
        </p>
        <div className="flex justify-end">
          <Button variant="primary" onClick={onDone}>
            Done
          </Button>
        </div>
      </div>
    );
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      <p className="text-sm text-fg-muted">
        Stops new orders at once and, if you choose, asks for resting orders to be cancelled. It does not close
        positions. It stays in force until someone resumes it.
      </p>
      <SelectField
        label="What to stop"
        value={scope}
        onChange={(event) => setChosen(event.target.value === "ACCOUNT" ? "ACCOUNT" : "TENANT")}
      >
        {wholeWorkspace ? <option value="TENANT">Everything in this workspace</option> : null}
        {account ? <option value="ACCOUNT">Only the account “{account.name}”</option> : null}
      </SelectField>
      <TextAreaField
        label="Reason"
        hint="Recorded in the audit trail."
        required
        maxLength={500}
        value={reason}
        onChange={(event) => setReason(event.target.value)}
      />
      <CheckboxField
        label="Cancel open orders"
        hint="Asks the venue to cancel every resting order in this scope."
        checked={cancelOrders}
        onChange={(event) => setCancelOrders(event.target.checked)}
      />
      <FormError error={halt.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Keep trading</Button>
        <Button type="submit" variant="danger" busy={halt.isPending} disabled={reason.trim() === ""}>
          Stop trading now
        </Button>
      </div>
    </form>
  );
}
