"use client";

import type { Schemas } from "@aadhi/contracts";
import { SelectField, TextField } from "@/components/ui/field";
import { goalCurrency, goalErrors, type Goal, type GoalText, type Options } from "@/lib/goal";
import { useStrategyTemplates } from "@/lib/queries";

/** The kinds of instrument a strategy's goal allows, or undefined when it has none. */
export function useGoalMarket(goal: Goal | null): ReadonlyArray<Schemas["AssetClass"]> | undefined {
  const templates = useStrategyTemplates();
  return goal ? templates.data?.markets?.find((item) => item.market === goal.market)?.asset_classes : undefined;
}

/** What the strategy is for: the first step, before its rules. Drawn from what the service offers. */
export function GoalFields({ value, options, onChange, hint }: { value: GoalText; options: Options; onChange: (next: GoalText) => void; hint?: string }) {
  const errors = goalErrors(value);
  const currency = goalCurrency(value, options);
  const currencies = options.markets?.find((item) => item.market === value.market)?.currencies ?? [];
  const objective = options.objectives?.find((item) => item.objective === value.objective);
  const unit = currency ? ` (${currency})` : "";
  return (
    <fieldset className="space-y-3 rounded-lg border border-line p-3">
      <legend className="px-1 text-sm font-medium">What it is for</legend>
      {hint ? <p className="text-xs text-fg-muted">{hint}</p> : null}
      <SelectField label="What it should do" hint={objective?.description} value={value.objective} onChange={(event) => onChange({ ...value, objective: event.target.value as GoalText["objective"] })}>
        <option value="">Choose</option>
        {(options.objectives ?? []).map((item) => (
          <option key={item.objective} value={item.objective}>
            {item.title}
          </option>
        ))}
      </SelectField>
      <SelectField label="Market" value={value.market} onChange={(event) => onChange({ ...value, market: event.target.value as GoalText["market"] })}>
        <option value="">Choose</option>
        {(options.markets ?? []).map((item) => (
          <option key={item.market} value={item.market}>
            {item.title}
          </option>
        ))}
      </SelectField>
      {currencies.length > 1 ? (
        <SelectField label="Currency" value={currency} onChange={(event) => onChange({ ...value, currency: event.target.value })}>
          {currencies.map((item) => (
            <option key={item} value={item}>
              {item}
            </option>
          ))}
        </SelectField>
      ) : null}
      <div className="grid gap-3 sm:grid-cols-2">
        <TextField
          label={`Most money to use${unit}`}
          inputMode="decimal"
          autoComplete="off"
          value={value.capital}
          error={errors.capital}
          onChange={(event) => onChange({ ...value, capital: event.target.value })}
        />
        <TextField
          label={`Largest loss to allow${unit}`}
          inputMode="decimal"
          autoComplete="off"
          value={value.loss}
          error={errors.loss}
          onChange={(event) => onChange({ ...value, loss: event.target.value })}
        />
      </div>
      <p className="text-xs text-fg-muted">This is saved and approved with the rules. A bot of this strategy cannot be given more money, a larger loss or another market.</p>
    </fieldset>
  );
}
