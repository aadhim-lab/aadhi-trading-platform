"use client";

import type { Schemas } from "@aadhi/contracts";
import type { Route } from "next";
import Link from "next/link";
import { budgetPartText, isBudgetCheck, reasonText, riskCheckHelp, riskCheckText } from "@/lib/copy";
import { formatFact } from "@/lib/format";
import { useRiskEvents } from "@/lib/queries";

/** The risk check that fails while the books of an account do not match what a statement or a fill says. */
const BOOKS = "books_reconciled";

/** The checks that fail while the platform may not rely on a connector or a legal rule (ADR 0049). */
const NOT_IN_FORCE: Record<string, string> = {
  connector_in_force: "The connection to this market is suspended or has ended",
  legal_rule_in_force: "The rule that allows this kind of market is suspended or has ended",
};

/** What stopped an order because the books differ, and what lifts it. Only the ledger's word does. */
export function BooksDiffer() {
  return (
    <>
      <span className="block">
        New orders that add exposure are refused in this account until the difference is settled. Orders that only reduce a position still pass. It
        lifts by itself when a newer statement agrees with the books, or when a missing fill is booked.
      </span>
      <Link href={"/portfolio/statements" as Route} className="inline-block font-medium underline underline-offset-4">
        See the differences
      </Link>
    </>
  );
}

/** A budget check sees the part that the order belongs to, with the order and all open ones in it. */
function OverBudget({ check }: { check: Partial<Schemas["RiskCheck"]> }) {
  const [amount = "", part] = (check.observed ?? "").split(" ").reverse();
  return (
    <span className="num block text-xs">
      Limit {formatFact(check.limit)}, with this order {formatFact(amount || null)}
      {part ? ` (${budgetPartText(part)})` : null}
    </span>
  );
}

/** The checks an order did not pass, each with its limit when it has one. */
export function FailedChecks({ checks }: { checks: ReadonlyArray<Partial<Schemas["RiskCheck"]>> }) {
  return (
    <ul className="space-y-1">
      {checks.map((check) => (
        <li key={check.check} className="rounded-lg bg-negative-soft px-3 py-2 text-negative">
          <span className="font-medium">{check.check === BOOKS ? "The books do not match a statement or a fill" : (NOT_IN_FORCE[check.check ?? ""] ?? riskCheckText(check.check ?? ""))}</span>
          {NOT_IN_FORCE[check.check ?? ""] ? (
            <span className="block text-xs">
              New orders that add exposure are refused for everyone. You can still cancel orders and reduce a position.
            </span>
          ) : check.check === BOOKS ? (
            <span className="block text-xs">
              <BooksDiffer />
            </span>
          ) : isBudgetCheck(check.check ?? "") ? (
            <OverBudget check={check} />
          ) : check.limit ? (
            <span className="num block text-xs">
              Limit {formatFact(check.limit)}, this order {formatFact(check.observed)}
            </span>
          ) : null}
          {check.check === BOOKS || NOT_IN_FORCE[check.check ?? ""] ? null : <span className="block text-xs">{riskCheckHelp(check.check ?? "")}</span>}
        </li>
      ))}
    </ul>
  );
}

/** Why risk refused an order, check by check, while its decision is among the newest ones. */
export function RefusedBecause({ order }: { order: Schemas["Order"] }) {
  const events = useRiskEvents(order.account_id);
  const decision = events.data?.find((item) => item.risk_decision_id === order.risk_decision_id);
  const failed = decision?.checks.filter((check) => !check.passed) ?? [];
  const reasons = (order.reason_codes ?? []).filter((code) => code !== "OK");
  return (
    <section aria-label="Why it was refused" className="space-y-2 text-sm">
      <h3 className="font-semibold">Why it was refused</h3>
      {failed.length > 0 ? <FailedChecks checks={failed} /> : <p>{reasons.map(reasonText).join(", ") || "The risk service gave no reason."}</p>}
    </section>
  );
}
