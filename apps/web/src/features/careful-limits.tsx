"use client";

import type { Schemas } from "@aadhi/contracts";
import Link from "next/link";
import { useState } from "react";
import { SimulatedBadge } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { MoneyText } from "@/components/ui/money";
import { Failure, FormError, Loading } from "@/components/ui/states";
import { isProblem, useIdempotencyKey } from "@/lib/api";
import { formatQuantity } from "@/lib/format";
import { LABELS, names } from "@/lib/limit-labels";
import { useMe, useRiskLimitSuggestion, useRiskPolicy, useUpdateRiskPolicy } from "@/lib/queries";
import { canSetLimits } from "@/lib/roles";

type Account = Schemas["Account"];
type Limits = Schemas["RiskLimits"];
type Suggestion = Schemas["RiskLimitsSuggestion"];

/** The limits by name, only those that are set. */
function LimitValues({ limits }: { limits: Limits }) {
  return (
    <dl className="space-y-1.5">
      {names(LABELS).map((name) => {
        const value = limits[name];
        if (value === undefined || value === null) return null;
        return (
          <div key={name} className="flex items-baseline justify-between gap-4 border-b border-line pb-1.5 last:border-0">
            <dt className="text-fg-muted">{LABELS[name]}</dt>
            <dd className="num text-right font-medium">{typeof value === "object" ? <MoneyText value={value} /> : formatQuantity(String(value))}</dd>
          </div>
        );
      })}
    </dl>
  );
}

/** Opens the careful limits of an account that has none. Shown only to a person who may set them. */
export function CarefulLimitsButton({ account }: { account: Account }) {
  const roles = useMe().data?.membership.roles ?? [];
  const [open, setOpen] = useState(false);
  if (!canSetLimits(roles)) return null;
  return (
    <>
      <Button variant="primary" onClick={() => setOpen(true)}>
        See careful limits
      </Button>
      <CarefulLimitsDialog account={account} open={open} onClose={() => setOpen(false)} />
    </>
  );
}

/** Limits worked out by the risk service, taken over with one press. Nothing is set before it. */
export function CarefulLimitsDialog({ account, open, onClose }: { account: Account; open: boolean; onClose: () => void }) {
  return (
    <Dialog open={open} onClose={onClose} title={`Careful limits for ${account.name}`}>
      <CarefulLimits account={account} onDone={onClose} />
    </Dialog>
  );
}

function CarefulLimits({ account, onDone }: { account: Account; onDone: () => void }) {
  const suggestion = useRiskLimitSuggestion(account.account_id, { amount: null, enabled: true });
  const update = useUpdateRiskPolicy();
  const { keyFor, reset } = useIdempotencyKey();
  if (suggestion.isPending) return <Loading rows={6} label="Working out careful limits" />;
  if (suggestion.isError) return <Failure error={suggestion.error} onRetry={() => void suggestion.refetch()} what="careful limits" />;
  const { limits, statement } = suggestion.data;
  return (
    <div className="space-y-4 text-sm">
      <p>{statement}</p>
      <LimitValues limits={limits} />
      <SimulatedBadge />
      <FormError error={update.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Link href="/risk" onClick={onDone} className={buttonClass("secondary")}>
          Choose my own on the Risk screen
        </Link>
        <Button
          variant="primary"
          busy={update.isPending}
          onClick={() =>
            update.mutate(
              { accountId: account.account_id, version: 0, body: limits, key: keyFor(limits) },
              {
                onSuccess: onDone,
                onError(error) {
                  if (isProblem(error) && error.status < 500) reset();
                },
              },
            )
          }
        >
          Use these limits
        </Button>
      </div>
    </div>
  );
}

export interface StartLimits {
  /** True until it is known whether the account has limits, and which it would get. */
  pending: boolean;
  /** The reading of the policy failed, so nothing can be agreed to. */
  policy: ReturnType<typeof useRiskPolicy>;
  /** The limits in force, or those the confirmation would set. Null while neither is known. */
  limits: Limits | null;
  /** What the confirmation has to set first. Null when limits are in force or cannot be set here. */
  first: Suggestion | null;
  /** True while a confirmation would lead to orders that are all refused. */
  blocked: boolean;
  suggestion: ReturnType<typeof useRiskLimitSuggestion>;
  maySet: boolean;
}

/**
 * The limits a guided start runs under. An account with none gets the careful ones of the risk
 * service with the same confirmation, when the person may set limits at all.
 */
export function useStartLimits(account: Account, amount: Schemas["Money"]): StartLimits {
  const policy = useRiskPolicy(account.account_id);
  const maySet = canSetLimits(useMe().data?.membership.roles ?? []);
  const missing = policy.data === null;
  const suggestion = useRiskLimitSuggestion(account.account_id, { amount: amount.amount, enabled: missing && maySet });
  const first = missing && maySet ? (suggestion.data ?? null) : null;
  return {
    pending: policy.isPending || (missing && maySet && suggestion.isPending),
    policy,
    limits: policy.data?.limits ?? first?.limits ?? null,
    first,
    blocked: missing && first === null,
    suggestion,
    maySet,
  };
}

/** Says what the confirmation sets, or why it cannot be given yet. Nothing when limits are in force. */
export function StartLimitsNote({ start }: { start: StartLimits }) {
  if (start.policy.data !== null) return null;
  if (start.first) {
    return (
      <section aria-label="Limits of the account" className="rounded-lg border border-line p-3">
        <p>
          <span className="font-medium">This account has no risk limits yet.</span> Your confirmation also sets these, so you do not have to work them out. {start.first.statement}
        </p>
        <details className="mt-2">
          <summary className="min-h-6 cursor-pointer font-medium">The limits you approve</summary>
          <div className="mt-2">
            <LimitValues limits={start.first.limits} />
          </div>
        </details>
      </section>
    );
  }
  return (
    <div role="status" className="space-y-2 rounded-lg bg-warning-soft px-3 py-2 text-warning">
      <p>
        <span className="font-medium">No risk limits are set for this account, so every order would be refused.</span>{" "}
        {start.maySet ? "Careful limits could not be worked out for this amount." : "A workspace administrator or risk officer has to set them first."}
      </p>
      {start.suggestion.isError ? (
        <>
          <FormError error={start.suggestion.error} />
          <Button size="sm" onClick={() => void start.suggestion.refetch()}>
            Try again
          </Button>{" "}
        </>
      ) : null}
      <Link href="/risk" className="font-medium underline underline-offset-4">
        Open the Risk screen
      </Link>
    </div>
  );
}
