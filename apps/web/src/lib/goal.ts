import type { Schemas } from "@aadhi/contracts";
import { Decimal } from "@aadhi/sdk";
import { isPositiveDecimal, plainDecimal } from "./format";
import { readPath, type Spec } from "./spec";

export type Goal = Schemas["StrategyGoal"];
export type Options = Pick<Schemas["StrategyTemplateList"], "markets" | "objectives">;
type Market = Schemas["StrategyMarket"];
type Objective = Schemas["StrategyObjective"];

/** The goal as it is typed: every field is text, and an empty one is not known yet. */
export interface GoalText {
  market: Market | "";
  objective: Objective | "";
  currency: string;
  capital: string;
  loss: string;
}

export const NO_GOAL: GoalText = { market: "", objective: "", currency: "", capital: "", loss: "" };

/** The goal a specification carries, or null. Specifications saved before goals existed have none. */
export function readGoal(spec: Spec): Required<{ [K in keyof Goal]: NonNullable<Goal[K]> }> | null {
  const text = (path: string) => {
    const value = readPath(spec, `goal.${path}`);
    return typeof value === "string" ? value : "";
  };
  const capital = { amount: text("capital.amount"), currency: text("capital.currency") };
  const maxLoss = { amount: text("max_loss.amount"), currency: text("max_loss.currency") };
  if (!text("market") || !text("objective") || !isPositiveDecimal(capital.amount) || !isPositiveDecimal(maxLoss.amount)) return null;
  return { market: text("market") as Market, objective: text("objective") as Objective, capital, max_loss: maxLoss };
}

export function goalText(goal: Goal | null | undefined): GoalText {
  if (!goal) return NO_GOAL;
  return {
    market: goal.market ?? "",
    objective: goal.objective ?? "",
    currency: goal.capital?.currency ?? goal.max_loss?.currency ?? "",
    capital: goal.capital?.amount ?? "",
    loss: goal.max_loss?.amount ?? "",
  };
}

/** What was typed, with what the text said in every field that was left empty. */
export function fillIn(typed: GoalText, read: Goal | null | undefined): GoalText {
  const found = goalText(read);
  return {
    market: typed.market || found.market,
    objective: typed.objective || found.objective,
    currency: typed.currency || found.currency,
    capital: typed.capital || found.capital,
    loss: typed.loss || found.loss,
  };
}

/** The currency the amounts are in: the chosen one, or the usual one of the market. */
export function goalCurrency(text: GoalText, options: Options): string {
  const allowed = options.markets?.find((item) => item.market === text.market)?.currencies ?? [];
  return allowed.includes(text.currency) ? text.currency : (allowed[0] ?? text.currency);
}

export function goalErrors(text: GoalText): { capital?: string; loss?: string } {
  const capital = plainDecimal(text.capital);
  const loss = plainDecimal(text.loss);
  const errors: { capital?: string; loss?: string } = {};
  if (capital !== "" && !isPositiveDecimal(capital)) errors.capital = "Enter a number above zero.";
  if (loss !== "" && !isPositiveDecimal(loss)) errors.loss = "Enter a number above zero.";
  else if (loss !== "" && isPositiveDecimal(capital) && Decimal.from(loss).compare(capital) > 0) errors.loss = "Not more than the money it may use.";
  return errors;
}

export const isEmpty = (text: GoalText) => !text.market && !text.objective && !text.capital.trim() && !text.loss.trim();

export function isComplete(text: GoalText): boolean {
  const errors = goalErrors(text);
  return text.market !== "" && text.objective !== "" && text.capital.trim() !== "" && text.loss.trim() !== "" && !errors.capital && !errors.loss;
}

/** The part of the goal that is filled in, as the service takes it. */
export function goalBody(text: GoalText, currency: string): Goal {
  const money = (typed: string) => ({ amount: plainDecimal(typed), currency });
  return {
    ...(text.market ? { market: text.market } : {}),
    ...(text.objective ? { objective: text.objective } : {}),
    ...(currency && text.capital.trim() ? { capital: money(text.capital) } : {}),
    ...(currency && text.loss.trim() ? { max_loss: money(text.loss) } : {}),
  };
}

/** The objective a kind of strategy usually serves, to start the form with. */
export function usualObjective(kind: Schemas["StrategyKind"], options: Options): Objective | "" {
  return options.objectives?.find((item) => item.kinds.includes(kind))?.objective ?? "";
}
