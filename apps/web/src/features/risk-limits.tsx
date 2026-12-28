"use client";

import type { Schemas } from "@aadhi/contracts";
import { TriangleAlert } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { TextField } from "@/components/ui/field";
import { MoneyText } from "@/components/ui/money";
import { Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { formatDateTime, formatQuantity, isPositiveDecimal } from "@/lib/format";
import { useMe, useRiskPolicy, useUpdateRiskPolicy } from "@/lib/queries";
import { canSetLimits } from "@/lib/roles";
import { BUDGET_LABELS, BudgetFields, BudgetsList, budgetDraft, budgetsComplete, budgetsToSend } from "./risk-budgets";

type Limits = Schemas["RiskLimits"];
type Policy = Schemas["RiskPolicy"];
type Account = Schemas["Account"];

const AMOUNTS = {
  max_order_notional: "Largest single order",
  max_position_notional: "Largest position in one instrument",
  max_gross_exposure: "Largest total exposure",
  max_daily_loss: "Largest loss in one day",
} as const;
const RATIOS = {
  max_drawdown_pct: "Largest fall from the peak (%)",
  max_leverage: "Largest leverage (times equity)",
} as const;
const OPTIONAL_RATIOS = {
  max_concentration_pct: "Largest share in one instrument (%)",
  price_collar_pct: "Furthest an order price may be from the market (%)",
  max_volatility_ratio: "Price movement against a usual day (times)",
} as const;
const OPTIONAL_COUNTS = {
  max_orders_per_minute: "Orders per minute",
  max_quote_age_ms: "Oldest price allowed (milliseconds)",
  max_losing_streak: "Losing trades in a row before a pause of 24 hours",
} as const;
const LABELS = { ...AMOUNTS, ...RATIOS, ...OPTIONAL_RATIOS, ...OPTIONAL_COUNTS };
type Field = keyof typeof LABELS;

const names = <T extends object>(group: T) => Object.keys(group) as Array<keyof T>;

export function LimitsCard({ account }: { account: Account }) {
  const policy = useRiskPolicy(account.account_id);
  const roles = useMe().data?.membership.roles ?? [];
  const [editing, setEditing] = useState(false);
  const mayEdit = canSetLimits(roles) && policy.isSuccess;
  return (
    <Card
      title={`Limits for ${account.name}`}
      aside={
        mayEdit ? (
          <Button size="sm" onClick={() => setEditing(true)}>
            {policy.data ? "Change limits" : "Set limits"}
          </Button>
        ) : null
      }
    >
      {policy.isPending ? (
        <Loading rows={4} label="Loading limits" />
      ) : policy.isError ? (
        <Failure error={policy.error} onRetry={() => void policy.refetch()} what="the limits" />
      ) : policy.data ? (
        <LimitsList policy={policy.data} />
      ) : (
        <p className="flex gap-2 text-sm">
          <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warning" />
          <span>
            <span className="font-medium">No limits are set.</span> Every order for this account is refused until an
            administrator or risk officer sets them.
          </span>
        </p>
      )}
      <Dialog open={editing} onClose={() => setEditing(false)} title={`Limits for ${account.name}`}>
        <LimitsForm account={account} policy={policy.data ?? null} onDone={() => setEditing(false)} />
      </Dialog>
    </Card>
  );
}

/** The limits as they are set: two of them are answered beside the others. */
const allLimits = (policy: Policy): Limits => ({ ...policy.limits, ...policy.pauses });

function LimitsList({ policy }: { policy: Policy }) {
  const limits = allLimits(policy);
  return (
    <>
      <dl className="grid gap-x-8 gap-y-2 text-sm md:grid-cols-2">
        {names(LABELS).map((name) => {
          const value = limits[name];
          return (
            <div key={name} className="flex items-baseline justify-between gap-4 border-b border-line pb-2">
              <dt className="text-fg-muted">{LABELS[name]}</dt>
              <dd className="num text-right font-medium">
                {value === undefined || value === null ? (
                  <span className="font-normal text-fg-muted">Platform default</span>
                ) : typeof value === "object" ? (
                  <MoneyText value={value} />
                ) : (
                  formatQuantity(String(value))
                )}
              </dd>
            </div>
          );
        })}
      </dl>
      <BudgetsList budgets={policy.budgets} />
      <p className="mt-3 text-xs text-fg-muted">
        Version {policy.version}, in force since <span className="num">{formatDateTime(policy.effective_from)}</span>.
      </p>
    </>
  );
}

function initial(limits: Limits | undefined): Record<Field, string> {
  const out = {} as Record<Field, string>;
  for (const name of names(LABELS)) {
    const value = limits?.[name];
    out[name] = value === undefined || value === null ? "" : typeof value === "object" ? value.amount : String(value);
  }
  return out;
}

function LimitsForm({ account, policy, onDone }: { account: Account; policy: Policy | null; onDone: () => void }) {
  // Fixed when the form opens: if someone else changes the limits meanwhile, the server
  // refuses this version instead of overwriting theirs.
  const [version] = useState(policy?.version ?? 0);
  const [values, setValues] = useState(() => initial(policy ? allLimits(policy) : undefined));
  const [budgets, setBudgets] = useState(() => budgetDraft(policy?.budgets));
  const update = useUpdateRiskPolicy();
  const { keyFor, reset } = useIdempotencyKey();
  const currency = policy?.limits.max_order_notional.currency ?? account.base_currency;

  const text = (name: Field) => values[name].trim().replaceAll(",", "");
  const isCount = (name: Field) => name in OPTIONAL_COUNTS;
  const errorOf = (name: Field): string | undefined => {
    const value = text(name);
    if (value === "") return undefined;
    if (isCount(name)) return /^[1-9]\d{0,8}$/.test(value) ? undefined : "Enter a whole number above zero.";
    return isPositiveDecimal(value) ? undefined : "Enter a number above zero.";
  };
  const required = [...names(AMOUNTS), ...names(RATIOS)];
  const complete = required.every((name) => text(name) !== "") && names(LABELS).every((name) => !errorOf(name)) && budgetsComplete(budgets);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!complete) return;
    // Amounts and ratios are sent as the exact text typed, never as a JavaScript number.
    const money = (name: keyof typeof AMOUNTS) => ({ amount: text(name), currency });
    const body: Limits = {
      max_order_notional: money("max_order_notional"),
      max_position_notional: money("max_position_notional"),
      max_gross_exposure: money("max_gross_exposure"),
      max_daily_loss: money("max_daily_loss"),
      max_drawdown_pct: text("max_drawdown_pct"),
      max_leverage: text("max_leverage"),
    };
    for (const name of names(OPTIONAL_RATIOS)) if (text(name)) body[name] = text(name);
    for (const name of names(OPTIONAL_COUNTS)) if (text(name)) body[name] = Number.parseInt(text(name), 10);
    const shares = budgetsToSend(budgets);
    if (shares) body.budgets = shares;
    update.mutate(
      { accountId: account.account_id, version, body, key: keyFor({ version, body }) },
      {
        onSuccess() {
          reset();
          onDone();
        },
      },
    );
  }

  const field = (name: Field, hint?: string) => (
    <TextField
      key={name}
      label={name in AMOUNTS ? `${LABELS[name]} (${currency})` : LABELS[name]}
      hint={hint}
      inputMode={isCount(name) ? "numeric" : "decimal"}
      autoComplete="off"
      required={(required as readonly Field[]).includes(name)}
      value={values[name]}
      error={errorOf(name)}
      onChange={(event) => setValues((current) => ({ ...current, [name]: event.target.value }))}
    />
  );

  return (
    <form onSubmit={submit} className="space-y-4">
      <p className="text-sm text-fg-muted">
        The risk service refuses any order that would break one of these. A change applies to the next order at once and is
        kept as a new version.
      </p>
      {names(AMOUNTS).map((name) => field(name))}
      {names(RATIOS).map((name) => field(name))}
      <fieldset className="space-y-4 border-t border-line pt-4">
        <legend className="sr-only">Optional limits</legend>
        <p className="text-sm font-medium">Optional. Left empty, the platform default applies, never no limit.</p>
        {names(OPTIONAL_RATIOS).map((name) => field(name))}
        {names(OPTIONAL_COUNTS).map((name) => field(name))}
      </fieldset>
      <BudgetFields draft={budgets} onChange={setBudgets} />
      <FormError error={update.error} labels={{ ...LABELS, ...BUDGET_LABELS }} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Cancel</Button>
        <Button type="submit" variant="primary" busy={update.isPending} disabled={!complete}>
          Save limits
        </Button>
      </div>
    </form>
  );
}
