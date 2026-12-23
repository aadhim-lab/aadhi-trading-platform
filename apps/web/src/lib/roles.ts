import type { Schemas } from "@aadhi/contracts";

type Role = Schemas["Role"];

const TRADERS: ReadonlySet<Role> = new Set(["RETAIL_TRADER", "PORTFOLIO_MANAGER", "TRADER_OPERATOR", "TENANT_ADMIN"]);

/** Who may place, change and cancel orders. The order manager enforces this. */
export function canTrade(roles: readonly Role[]): boolean {
  return roles.some((role) => TRADERS.has(role));
}

/**
 * Who sets limits, approves mandates for others, stops the whole workspace and resumes. The
 * risk service enforces this; the screens use it only to avoid offering what it would refuse.
 */
export function canSetLimits(roles: readonly Role[]): boolean {
  return roles.includes("TENANT_ADMIN") || roles.includes("RISK_OFFICER");
}
