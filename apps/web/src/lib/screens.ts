import type { Schemas } from "@aadhi/contracts";

type Screen = Schemas["ProductScreen"];

/** The first match counts, so a narrower address stands before a wider one. */
const SCREENS: ReadonlyArray<readonly [RegExp, Screen]> = [
  [/^\/$/, "HOME"],
  [/^\/markets(\/compare|\/watch)?$/, "MARKETS"],
  [/^\/markets\//, "INSTRUMENT"],
  [/^\/strategies\/opportunities(\/|$)/, "OPPORTUNITIES"],
  [/^\/strategies\/backtests\//, "BACKTEST"],
  [/^\/strategies(\/|$)/, "STRATEGIES"],
  [/^\/bots(\/|$)/, "BOTS"],
  [/^\/start$/, "STRATEGIES"],
  [/^\/trade$/, "TRADE"],
  [/^\/portfolio(\/|$)/, "PORTFOLIO"],
  [/^\/risk(\/|$)/, "RISK"],
  [/^\/decisions(\/|$)/, "DECISION"],
  [/^\/reports$/, "REPORTS"],
  [/^\/costs$/, "COSTS"],
  [/^\/import$/, "IMPORT"],
  [/^\/alerts$/, "ALERTS"],
  [/^\/assistant$/, "ASSISTANT"],
  [/^\/accounts$/, "ACCOUNTS"],
  [/^\/people$/, "PEOPLE"],
  [/^\/audit$/, "AUDIT"],
  [/^\/settings$/, "SETTINGS"],
  [/^\/guide$/, "GUIDE"],
];

/** The name of the screen at an address. Only this name is ever sent, never the address itself. */
export function screenOf(path: string): Screen | null {
  return SCREENS.find(([pattern]) => pattern.test(path))?.[1] ?? null;
}
