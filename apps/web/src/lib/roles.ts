import type { Schemas } from "@aadhi/contracts";

type Role = Schemas["Role"];

const BUILDERS: ReadonlySet<Role> = new Set([
  "RESEARCHER",
  "RETAIL_TRADER",
  "PORTFOLIO_MANAGER",
  "TRADER_OPERATOR",
  "TENANT_ADMIN",
  "STRATEGY_PUBLISHER",
]);

/** Who may build and test strategies. The research service enforces this. */
export function canBuildStrategies(roles: readonly Role[]): boolean {
  return roles.some((role) => BUILDERS.has(role));
}

const TRADERS: ReadonlySet<Role> = new Set(["RETAIL_TRADER", "PORTFOLIO_MANAGER", "TRADER_OPERATOR", "TENANT_ADMIN"]);

/** Who may place, change and cancel orders. The order manager enforces this. */
export function canTrade(roles: readonly Role[]): boolean {
  return roles.some((role) => TRADERS.has(role));
}

const ACCOUNT_CREATORS: ReadonlySet<Role> = new Set(["RETAIL_TRADER", "PORTFOLIO_MANAGER", "TENANT_ADMIN"]);

/** Who may make an account. The control service enforces this. */
export function canCreateAccounts(roles: readonly Role[]): boolean {
  return roles.some((role) => ACCOUNT_CREATORS.has(role));
}

/**
 * Who sets limits, approves mandates for others, stops the whole workspace and resumes. The
 * risk service enforces this; the screens use it only to avoid offering what it would refuse.
 */
export function canSetLimits(roles: readonly Role[]): boolean {
  return roles.includes("TENANT_ADMIN") || roles.includes("RISK_OFFICER");
}

/** Who may see what the assistant used this month. The assistant service enforces this. */
export function seesAssistantUsage(roles: readonly Role[]): boolean {
  return canSetLimits(roles) || roles.includes("COMPLIANCE_OFFICER");
}

/** Who may read the audit trail and the workspace's use. The control service enforces this. */
export const OVERSIGHT: readonly Role[] = ["TENANT_ADMIN", "COMPLIANCE_OFFICER", "RISK_OFFICER"];
