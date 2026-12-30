import type { Schemas } from "@aadhi/contracts";
import { DECISION, ORDER_STATE, SIDE, humanize, reasonText } from "@/lib/copy";
import { formatQuantity } from "@/lib/format";
import { FailedChecks } from "./risk-checks";

type DecisionCode = Schemas["DecisionCode"];

const text = (value: unknown): string | null => (typeof value === "string" && value !== "" ? value : null);
const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);
const reasons = (value: unknown): string =>
  list(value)
    .filter((code): code is string => typeof code === "string" && code !== "OK")
    .map(reasonText)
    .join(", ");

/**
 * What an event says, read from its signed payload. Anything not understood is left out, never guessed.
 * `amounts` false leaves out the figures of a failed check, which can be worked out from a provider's prices.
 */
export function EventFacts({ event, amounts = true }: { event: Schemas["PassportEvent"]; amounts?: boolean }) {
  const { payload } = event;
  switch (event.event_type) {
    case "CANDIDATE_ADMITTED": {
      const side = text(payload.side);
      const quantity = text(payload.quantity);
      if (!side || !quantity || !/^\d+(\.\d+)?$/.test(quantity)) return null;
      return (
        <p>
          {side in SIDE ? SIDE[side as Schemas["Side"]] : humanize(side)} <span className="num">{formatQuantity(quantity)}</span>
        </p>
      );
    }
    case "RISK_DECIDED": {
      const checks = list(payload.checks) as Array<Partial<Schemas["RiskCheck"]>>;
      const failed = checks.filter((check) => check.passed === false);
      return (
        <>
          <p>
            {payload.outcome === "APPROVED" ? "Accepted" : "Refused"}. {checks.length - failed.length} of {checks.length} checks passed.
          </p>
          {amounts && failed.length > 0 ? (
            <div className="mt-1">
              <FailedChecks checks={failed} />
            </div>
          ) : null}
        </>
      );
    }
    case "DECISION_MADE": {
      const code = text(payload.decision_code);
      const why = reasons(payload.reason_codes);
      return code ? (
        <p>
          {DECISION[code as DecisionCode] ?? humanize(code)}
          {why ? `: ${why}` : ""}
        </p>
      ) : null;
    }
    case "ORDER_STATE": {
      const state = text(payload.state);
      return state ? <p>{ORDER_STATE[state as Schemas["OrderState"]] ?? humanize(state)}</p> : null;
    }
    case "ELIGIBILITY_CHECKED": {
      const status = text(payload.eligibility_status);
      const why = reasons(payload.reason_codes);
      return status ? (
        <p>
          {humanize(status)}
          {why ? `: ${why}` : ""}
        </p>
      ) : null;
    }
    case "RECONCILED":
      return <p>{payload.status === "RECONCILED" ? "The books agree." : "A difference was found and needs review."}</p>;
    case "CORRECTION": {
      const why = text(payload.reason);
      return why ? <p>{why}</p> : null;
    }
    default:
      return null;
  }
}
