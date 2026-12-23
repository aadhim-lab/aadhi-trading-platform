import type { Schemas } from "@aadhi/contracts";
import { isPositiveDecimal, plainDecimal } from "./format";
import { Decimal } from "@aadhi/sdk";

export type Spec = Record<string, unknown>;
type Parameter = Schemas["StrategyParameter"];

function isObject(value: unknown): value is Spec {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The value at a dotted path such as "params.fast_period", or undefined. */
export function readPath(spec: Spec, path: string): unknown {
  return path.split(".").reduce<unknown>((at, name) => (isObject(at) ? at[name] : undefined), spec);
}

/** A copy of `spec` with the value at `path` replaced, or removed when `value` is undefined. */
export function writePath(spec: Spec, path: string, value: unknown): Spec {
  const [name = "", ...rest] = path.split(".");
  const copy = { ...spec };
  if (rest.length > 0) {
    const inner = copy[name];
    copy[name] = writePath(isObject(inner) ? inner : {}, rest.join("."), value);
  } else if (value === undefined) delete copy[name];
  else copy[name] = value;
  return copy;
}

/** A value as the text shown in its field. */
export function parameterText(spec: Spec, parameter: Parameter): string {
  const value = readPath(spec, parameter.path);
  return typeof value === "string" || typeof value === "number" ? String(value) : "";
}

/** What is wrong with the text typed for a parameter. An empty optional value is fine. */
export function parameterError(parameter: Parameter, typed: string, required: boolean): string | undefined {
  const text = plainDecimal(typed);
  if (parameter.value_type === "CHOICE") return undefined;
  if (text === "") return required ? "Enter a value." : undefined;
  if (parameter.value_type === "INTEGER" ? !/^[1-9]\d{0,8}$/.test(text) : !isPositiveDecimal(text)) {
    return parameter.value_type === "INTEGER" ? "Enter a whole number above zero." : "Enter a number above zero.";
  }
  const value = Decimal.from(text);
  if (parameter.minimum && value.compare(parameter.minimum) < 0) return `At least ${parameter.minimum}.`;
  if (parameter.maximum && value.compare(parameter.maximum) > 0) return `At most ${parameter.maximum}.`;
  return undefined;
}

/** The typed text as the specification wants it: counts are integers, all other figures are decimal text. */
export function parameterValue(parameter: Parameter, typed: string): unknown {
  if (parameter.value_type === "CHOICE") return typed;
  const text = plainDecimal(typed);
  if (text === "") return undefined;
  return parameter.value_type === "INTEGER" ? Number.parseInt(text, 10) : text;
}

/** The target weights of a rebalancing strategy, or null for every other kind. */
export function readWeights(spec: Spec): Record<string, string> | null {
  const weights = readPath(spec, "params.weights");
  if (!isObject(weights)) return null;
  return Object.fromEntries(Object.entries(weights).map(([id, share]) => [id, String(share)]));
}

/** The values a walk-forward test tries for each tunable parameter. */
export function readTunable(spec: Spec): Array<{ path: string; values: string }> {
  const tunable = spec.tunable;
  if (!isObject(tunable)) return [];
  return Object.entries(tunable).flatMap(([path, values]) => (Array.isArray(values) ? [{ path, values: values.join(", ") }] : []));
}

/** The values a bot may choose from for each tunable parameter, as the version lists them. */
export function tunableChoices(spec: Spec): Array<{ path: string; values: ReadonlyArray<string | number> }> {
  const tunable = spec.tunable;
  if (!isObject(tunable)) return [];
  return Object.entries(tunable).flatMap(([path, values]) =>
    Array.isArray(values) ? [{ path, values: values.filter((value): value is string | number => typeof value === "string" || typeof value === "number") }] : [],
  );
}

/** "params.indicators.fast.period" as "fast period". */
export function parameterName(path: string): string {
  return path.replace(/^(params|risk)\.(indicators\.)?/, "").replaceAll(/[._]/g, " ");
}

/** The server's summary with the paths of tunable values written as words. */
export function readableSummary(text: string): string {
  return text.replaceAll(/\b(?:params|risk)(?:\.\w+)+/g, parameterName);
}
