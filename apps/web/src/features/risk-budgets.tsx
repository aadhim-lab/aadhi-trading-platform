"use client";

import type { Schemas } from "@aadhi/contracts";
import { Decimal } from "@aadhi/sdk";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField, TextField } from "@/components/ui/field";
import { formatPercent, isPositiveDecimal, shorten } from "@/lib/format";
import { useStrategies } from "@/lib/queries";

type Budgets = Schemas["RiskBudgets"];

const SHARES = {
  max_venue_exposure_pct: "Any one market place (%)",
  max_asset_class_exposure_pct: "Any one kind of market (%)",
  max_currency_exposure_pct: "Any one currency (%)",
  max_strategy_exposure_pct: "Any one strategy (%)",
  max_correlated_exposure_pct: "Positions that move together (%)",
} as const;
type Share = keyof typeof SHARES;
const NAMES = Object.keys(SHARES) as Share[];

const TOGETHER = "Instruments whose daily prices mostly rise and fall together. A holding that offsets another makes the total smaller. One with fewer than 15 days of prices in common with the order counts as moving with it.";

/** The most named shares of each kind that the service keeps. */
const MOST = 50;

interface Named {
  kind: "venue" | "strategy";
  id: string;
  share: string;
}

/** The shares as they are typed. `touched` stays false until somebody changes one of them. */
export interface BudgetDraft {
  shares: Record<Share, string>;
  named: readonly Named[];
  touched: boolean;
}

export function budgetDraft(budgets: Budgets | undefined): BudgetDraft {
  return {
    shares: Object.fromEntries(NAMES.map((name) => [name, budgets?.[name] ?? ""])) as Record<Share, string>,
    named: namedOf(budgets),
    touched: false,
  };
}

const namedOf = (budgets: Budgets | undefined): Named[] => [
  ...(budgets?.venue_budgets ?? []).map((item) => ({ kind: "venue" as const, id: item.venue, share: item.max_exposure_pct })),
  ...(budgets?.strategy_budgets ?? []).map((item) => ({ kind: "strategy" as const, id: item.strategy_version_id, share: item.max_exposure_pct })),
];

function shareError(typed: string): string | undefined {
  // A comma is refused, not taken out: 1,5 would become 15.
  const text = typed.trim();
  return isPositiveDecimal(text) && Decimal.from(text).compare("100") <= 0 ? undefined : "Enter a number above zero, up to 100.";
}

/** A share for everything of a kind may be left empty; one that names a venue or strategy may not. */
export const budgetsComplete = (draft: BudgetDraft): boolean =>
  NAMES.every((name) => draft.shares[name].trim() === "" || !shareError(draft.shares[name])) && draft.named.every((item) => !shareError(item.share));

/**
 * What to send. Nothing when no share was changed, because the service then keeps the ones that
 * are set. Otherwise all of them, exactly as typed; none at all clears them.
 */
export function budgetsToSend(draft: BudgetDraft): Budgets | undefined {
  if (!draft.touched) return undefined;
  const body: Budgets = {};
  for (const name of NAMES) {
    const share = draft.shares[name].trim();
    if (share) body[name] = share;
  }
  const own = (kind: Named["kind"]) => draft.named.filter((item) => item.kind === kind);
  const venues = own("venue").map((item) => ({ venue: item.id, max_exposure_pct: item.share.trim() }));
  const strategies = own("strategy").map((item) => ({ strategy_version_id: item.id, max_exposure_pct: item.share.trim() }));
  if (venues.length) body.venue_budgets = venues;
  if (strategies.length) body.strategy_budgets = strategies;
  return body;
}

/** How the service names these fields when it refuses one. */
export const BUDGET_LABELS: Readonly<Record<string, string>> = Object.fromEntries(NAMES.map((name) => [`budgets.${name}`, SHARES[name]]));

/** Every version of every strategy read so far, by its ID, in words. */
function useVersionNames() {
  const strategies = useStrategies();
  const versions = (strategies.data?.pages ?? []).flatMap((page) => page.items).flatMap((strategy) =>
    strategy.versions.map((version) => ({
      id: version.strategy_version_id,
      name: `${strategy.name}, version ${version.version}`,
      approved: version.review?.status === "APPROVED",
    })),
  );
  return { strategies, versions, nameOf: (id: string) => versions.find((item) => item.id === id)?.name ?? `Strategy ${shorten(id)}` };
}

/** The shares that are set. Says so when there are none, because then only the total limit holds. */
export function BudgetsList({ budgets }: { budgets: Budgets | undefined }) {
  const { nameOf } = useVersionNames();
  const rows = [
    ...NAMES.flatMap((name) => (budgets?.[name] ? [{ key: name as string, label: SHARES[name].replace(" (%)", ""), share: budgets[name] }] : [])),
    ...namedOf(budgets).map((item) => ({ key: item.id, label: item.kind === "venue" ? `Market place ${item.id}` : nameOf(item.id), share: item.share })),
  ];
  return (
    <section aria-label="Shares of the total exposure" className="mt-4 text-sm">
      <h3 className="font-semibold">Shares of the total exposure</h3>
      {rows.length === 0 ? (
        <p className="mt-1 text-fg-muted">None set. One market place, kind of market, currency or strategy may take the whole of the largest total exposure.</p>
      ) : (
        <dl className="mt-2 grid gap-x-8 gap-y-2 md:grid-cols-2">
          {rows.map((row) => (
            <div key={row.key} className="flex items-baseline justify-between gap-4 border-b border-line pb-2">
              <dt className="min-w-0 break-words text-fg-muted">{row.label}</dt>
              <dd className="num text-right font-medium">{formatPercent(row.share)}</dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}

export function BudgetFields({ draft, onChange }: { draft: BudgetDraft; onChange: (draft: BudgetDraft) => void }) {
  const { strategies, versions, nameOf } = useVersionNames();
  const [adding, setAdding] = useState("");
  const change = (part: Partial<BudgetDraft>) => onChange({ ...draft, ...part, touched: true });
  const taken = draft.named.filter((item) => item.kind === "strategy");
  const free = versions.filter((item) => item.approved && !taken.some((own) => own.id === item.id));
  return (
    <fieldset className="space-y-4 border-t border-line pt-4">
      <legend className="sr-only">Shares of the total exposure</legend>
      <div>
        <p className="text-sm font-medium">Shares of the largest total exposure. Optional.</p>
        <p className="mt-1 text-xs text-fg-muted">
          How much of that limit one part may take, so that not everything depends on it. Left empty, it may take all of it. Open orders count, and orders
          that only reduce a position still pass.
        </p>
      </div>
      {NAMES.map((name) => (
        <TextField
          key={name}
          label={SHARES[name]}
          hint={name === "max_correlated_exposure_pct" ? TOGETHER : name === "max_strategy_exposure_pct" ? "Orders placed by hand belong to no strategy." : undefined}
          inputMode="decimal"
          autoComplete="off"
          value={draft.shares[name]}
          error={draft.shares[name].trim() ? shareError(draft.shares[name]) : undefined}
          onChange={(event) => change({ shares: { ...draft.shares, [name]: event.target.value } })}
        />
      ))}
      {draft.named.map((item) => {
        const label = item.kind === "venue" ? `Market place ${item.id}` : nameOf(item.id);
        return (
          <div key={`${item.kind}:${item.id}`} className="space-y-1">
            <TextField
              label={`${label} (%)`}
              inputMode="decimal"
              autoComplete="off"
              required
              value={item.share}
              error={item.share.trim() ? shareError(item.share) : undefined}
              onChange={(event) => change({ named: draft.named.map((own) => (own === item ? { ...own, share: event.target.value } : own)) })}
            />
            <Button size="sm" variant="ghost" aria-label={`Remove the share for ${label}`} onClick={() => change({ named: draft.named.filter((own) => own !== item) })}>
              Remove
            </Button>
          </div>
        );
      })}
      {free.length > 0 && taken.length < MOST ? (
        <div className="space-y-2">
          <SelectField label="Give one strategy its own share" hint="Used for this strategy instead of the share for any one strategy." value={adding} onChange={(event) => setAdding(event.target.value)}>
            <option value="">Choose approved rules</option>
            {free.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </SelectField>
          <Button
            size="sm"
            disabled={!adding}
            onClick={() => {
              change({ named: [...draft.named, { kind: "strategy", id: adding, share: "" }] });
              setAdding("");
            }}
          >
            Add this strategy
          </Button>
        </div>
      ) : null}
      {strategies.hasNextPage ? (
        <Button size="sm" busy={strategies.isFetchingNextPage} onClick={() => void strategies.fetchNextPage()}>
          Load more strategies
        </Button>
      ) : null}
    </fieldset>
  );
}
