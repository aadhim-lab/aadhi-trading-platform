import type { Schemas } from "@aadhi/contracts";

type Role = Schemas["Role"];

/**
 * Who sets limits, approves mandates for others, stops the whole workspace and resumes. The
 * risk service enforces this; the screens use it only to avoid offering what it would refuse.
 */
export function canSetLimits(roles: readonly Role[]): boolean {
  return roles.includes("TENANT_ADMIN") || roles.includes("RISK_OFFICER");
}
