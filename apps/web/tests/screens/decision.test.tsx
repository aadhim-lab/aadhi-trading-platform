import type { Schemas } from "@aadhi/contracts";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { DecisionScreen } from "@/features/decision";
import { brand } from "@/lib/brand";
import { createFakeApi, IDS, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const DECISION = "dec_01jg2m4t6y8a0c2e4g6j8m0p2r";
const T0 = "2026-12-24T09:15:00Z";

function event(sequence: number, type: Schemas["PassportEventType"], payload: Record<string, unknown>): Schemas["PassportEvent"] {
  return {
    decision_id: DECISION,
    tenant_id: IDS.tenant,
    sequence,
    event_type: type,
    event_time: T0,
    knowledge_time: T0,
    payload,
    payload_hash: "a".repeat(64),
    previous_hash: sequence === 0 ? null : "b".repeat(64),
    event_hash: String(sequence).repeat(64),
    schema_version: 1,
    signing_key_id: "key-1",
    signature: "c2ln",
    simulated: true,
  };
}

function refused(): FakeApi {
  const api = createFakeApi();
  api.state.decisions[DECISION] = {
    passport: {
      decision_id: DECISION,
      tenant_id: IDS.tenant,
      account_ref: "acct-1",
      candidate_hash: "a".repeat(64),
      instrument_id: IDS.instrument,
      decision_time_utc: T0,
      sequence: 2,
      strategy_version: "manual-order@1",
      decision_code: "REJECTED",
      reason_codes: ["RISK_LIMIT"],
      reconciliation_status: "NOT_APPLICABLE",
      previous_hash: null,
      schema_version: 1,
      signing_key_id: "key-1",
      signature: "c2ln",
      absences: [],
      plain_reason: "The order was refused. Reason: over a risk limit.",
      mode: "PAPER",
      simulated: true,
    },
    timeline: {
      decision_id: DECISION,
      complete: true,
      simulated: true,
      events: [
        event(0, "CANDIDATE_ADMITTED", { side: "BUY", quantity: "10000" }),
        event(1, "RISK_DECIDED", {
          outcome: "REJECTED",
          checks: [
            { check: "kill_switch", passed: true },
            { check: "max_order_notional", passed: false, limit: "100000", observed: "1947201.00" },
          ],
        }),
        event(2, "DECISION_MADE", { decision_code: "REJECTED", reason_codes: ["RISK_LIMIT"] }),
      ],
    },
  };
  return api;
}

describe("decision record (V3-13.15, V3-13.19)", () => {
  it("explains a refused order from its signed events, in order", async () => {
    renderScreen(<DecisionScreen decisionId={DECISION} />, refused());
    expect(await screen.findByText("The order was refused. Reason: over a risk limit.")).toBeInTheDocument();
    expect(screen.getByText(brand.simulatedLabel)).toBeInTheDocument();
    expect(screen.getByText("A person, by hand")).toBeInTheDocument();
    const steps = (await screen.findAllByText(/^(Request received|Risk check done|Decision made)$/));
    expect(steps.map((step) => step.textContent)).toEqual(["Request received", "Risk check done", "Decision made"]);
    expect(screen.getByText(/1 of 2 checks passed/)).toBeInTheDocument();
    expect(screen.getByText("Limit 1,00,000, this order 19,47,201.00")).toBeInTheDocument();
  });

  it("says so when a decision cannot be read, and shows nothing in its place", async () => {
    renderScreen(<DecisionScreen decisionId={DECISION} />);
    expect(await screen.findByText("Could not load this decision")).toBeInTheDocument();
    expect(screen.queryByText("Why")).not.toBeInTheDocument();
  });
});

describe("signed copy (V3-28.08)", () => {
  it("offers the files and checks exactly the signed file", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<DecisionScreen decisionId={DECISION} />, refused());
    await user.click(await screen.findByRole("button", { name: "Make a copy" }));
    const link = await screen.findByRole("link", { name: "Signed record (JSON)" });
    expect(link).toHaveAttribute("href", `/api/v1/exports/${api.state.exports[0]!.export_id}/files/JSON_MANIFEST`);
    expect(link).toHaveAttribute("download", `${DECISION}.json`);
    await user.click(screen.getByRole("button", { name: "Check the signatures" }));
    expect(await screen.findByText(/Every signature is valid and nothing is missing\. 3 events checked/)).toBeInTheDocument();
    const checked = api.requests.find((item) => item.path === "/v1/passport/verify")!.body as Schemas["PassportManifest"];
    expect(checked.events).toEqual(api.state.decisions[DECISION]!.timeline.events);
  });

  it("never calls an altered record valid", async () => {
    const user = userEvent.setup();
    const api = refused();
    api.state.verification = { valid: false, status: "TAMPERED", checked_events: 1, first_failed_sequence: 1 };
    renderScreen(<DecisionScreen decisionId={DECISION} />, api);
    await user.click(await screen.findByRole("button", { name: "Make a copy" }));
    await user.click(await screen.findByRole("button", { name: "Check the signatures" }));
    expect(await screen.findByText(/altered after it was signed/)).toBeInTheDocument();
    expect(screen.queryByText(/is valid/)).not.toBeInTheDocument();
  });
});

function proposed(): FakeApi {
  const api = refused();
  api.state.decisions[DECISION]!.passport.strategy_version = "sv_01jg2m4t6y8a0c2e4g6j8m0p2r";
  return api;
}

describe("running a decision again (V3-13.15)", () => {
  it("is not offered for an order a person placed, which has no rules to run again", async () => {
    renderScreen(<DecisionScreen decisionId={DECISION} />, refused());
    expect(await screen.findByText("A person, by hand")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run it again" })).not.toBeInTheDocument();
  });

  it("asks for an evidence replay and says what it found", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<DecisionScreen decisionId={DECISION} />, proposed());
    await user.click(await screen.findByRole("button", { name: "Run it again" }));
    expect(await screen.findByText("Same decision again")).toBeInTheDocument();
    expect(screen.getByText("The same inputs give the same decision.")).toBeInTheDocument();
    expect(api.requests.find((item) => item.path === "/v1/replays")!.body).toEqual({ decision_id: DECISION, replay_type: "EVIDENCE", seed: 0 });
  });

  it("is not offered for a bot's order, and names the strategy behind it", async () => {
    const api = proposed();
    api.state.decisions[DECISION]!.passport.strategy_version = "stv_1";
    api.state.decisions[DECISION]!.timeline.events[0]!.payload = { side: "BUY", quantity: "1", policy_version: "bot-rules@1" };
    api.state.strategies = [
      {
        strategy_id: "stg_1",
        tenant_id: IDS.tenant,
        name: "Trend one",
        kind: "TREND_FOLLOWING",
        status: "DRAFT",
        created_by: IDS.user,
        created_at: T0,
        versions: [
          { strategy_version_id: "stv_1", strategy_id: "stg_1", version: 1, spec: {}, spec_hash: "b".repeat(64), sdk_version: "1", created_by: IDS.user, created_at: T0 },
        ],
      },
    ];
    renderScreen(<DecisionScreen decisionId={DECISION} />, api);
    expect(await screen.findByRole("link", { name: "Trend one, version 1" })).toHaveAttribute("href", "/strategies/stg_1");
    await screen.findByText("Request received");
    expect(screen.queryByRole("button", { name: "Run it again" })).not.toBeInTheDocument();
  });

  it("names what did not match", async () => {
    const user = userEvent.setup();
    const api = proposed();
    api.state.replay = { status: "MISMATCHED", detail: "The replay gave another answer.", differences: ["net_edge"] };
    renderScreen(<DecisionScreen decisionId={DECISION} />, api);
    await user.click(await screen.findByRole("button", { name: "Run it again" }));
    expect(await screen.findByText("Different decision")).toBeInTheDocument();
    expect(screen.getByText(/Did not match: Net edge/)).toBeInTheDocument();
    expect(screen.queryByText("Same decision again")).not.toBeInTheDocument();
  });
});

const inr = (amount: string) => ({ amount, currency: "INR" });

/** A counterfactual replay as the server sends it. */
function whatIf(): Partial<Schemas["ScenarioJob"]> {
  const common = { available: true, absence_reason: null, simulated: true };
  return {
    status: "MATCHED",
    detail: "The record was reproduced. With the change, the same rules decide otherwise.",
    original_decision_code: "PROPOSED",
    replayed_decision_code: "NO_TRADE",
    outcome_kind: "HYPOTHETICAL",
    hypothetical_outcome: inr("0"),
    results: {
      expected: { ...common, kind: "EXPECTED", label: "Expected when decided: a forecast, not a result", decision_code: "PROPOSED", gross_edge: inr("3000"), net_edge: inr("2650.00"), conservative_net_edge: inr("900.00"), statement: "What the record says." },
      actual: { ...common, kind: "ACTUAL", label: "Actual, as recorded", order_refs: [], order_state: null, fill_refs: [], reconciliation_status: null, outcome_ref: null, statement: "No order is recorded." },
      hypothetical: { ...common, kind: "HYPOTHETICAL", label: "Hypothetical: an alternative, not a result", basis: "COUNTERFACTUAL", decision_code: "NO_TRADE", gross_edge: inr("60000"), net_edge: inr("41000.00"), conservative_net_edge: inr("-1200.00"), statement: "It did not happen and nothing was traded on it." },
    },
    counterfactual: {
      alternative: { kind: "CHANGED_INPUTS", quantity: "2000" },
      alternative_artifact_hash: "e".repeat(64),
      changed: ["quantity"],
      decision_changed: true,
      reason_codes: ["RISK_LIMIT"],
      as_of: T0,
      policy_version: "voro-policy@1",
      fee_schedule_version: "paper-assumed@1",
      benchmark_ref: null,
      estimated_cost: inr("19000.00"),
      fill_estimate: { model: "recorded-touch@1", state: "FULL", requested_quantity: "2000", fillable_quantity: "2000", share_of_shown_size: "0.4", statement: "5000 was shown at the best price at that moment." },
      net_edge_low: inr("-29000.00"),
      net_edge_high: inr("81000.00"),
      limits: ["It does not say what the market did afterwards."],
      label: "Hypothetical: an alternative, not a result",
      simulated: true,
    },
  };
}

describe("what another choice would have decided (V3-27.12)", () => {
  it("shows the recorded and the hypothetical figures apart, with what the estimate leaves out", async () => {
    const user = userEvent.setup();
    const api = proposed();
    api.state.replay = whatIf();
    renderScreen(<DecisionScreen decisionId={DECISION} />, api);
    await user.selectOptions(await screen.findByLabelText("Instead of what was decided"), "Another quantity");
    await user.click(screen.getByRole("button", { name: "Work it out" }));
    expect(await screen.findByText("Enter a quantity above zero.")).toBeInTheDocument();
    expect(api.requests.some((item) => item.path === "/v1/replays")).toBe(false);

    await user.type(screen.getByLabelText("Quantity"), "2,000");
    await user.click(screen.getByRole("button", { name: "Work it out" }));
    expect(await screen.findByText("The rules would have decided otherwise.")).toBeInTheDocument();
    expect(api.requests.find((item) => item.path === "/v1/replays")!.body).toEqual({
      decision_id: DECISION,
      replay_type: "COUNTERFACTUAL",
      alternative: { kind: "CHANGED_INPUTS", quantity: "2000" },
      seed: 0,
    });
    const row = screen.getByRole("row", { name: /Expected after costs/ });
    expect(within(row).getAllByRole("cell").map((cell) => cell.textContent)).toEqual(["+₹2,650.00", "+₹41,000.00"]);
    expect(screen.getByRole("columnheader", { name: "Hypothetical" })).toBeInTheDocument();
    expect(screen.getByText("Hypothetical: an alternative, not a result.")).toBeInTheDocument();
    expect(screen.getByText("It does not say what the market did afterwards.")).toBeInTheDocument();
    expect(screen.getByText(/2,000 of 2,000 could have been filled/)).toBeInTheDocument();
    // The check of the decision itself is another card and says nothing of this.
    expect(screen.queryByText("Same decision again")).not.toBeInTheDocument();
  });

  it("gives no figure when the record cannot be relied on", async () => {
    const user = userEvent.setup();
    const api = proposed();
    const found = whatIf();
    api.state.replay = {
      ...found,
      status: "UNVERIFIABLE",
      detail: "The record lacks what the estimate needs: quote.",
      results: { ...found.results!, hypothetical: { ...found.results!.hypothetical, available: false, absence_reason: "NOT_PROVIDED", decision_code: null, net_edge: null } },
    };
    renderScreen(<DecisionScreen decisionId={DECISION} />, api);
    await user.click(await screen.findByRole("button", { name: "Work it out" }));
    expect(await screen.findByText("This could not be worked out.")).toBeInTheDocument();
    expect(screen.getByText("The record lacks what the estimate needs: quote.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});

describe("a record worked out from restricted prices (V3-14.05)", () => {
  it("carries the provider's line at the top", async () => {
    const api = refused();
    const line = "Contains figures derived from CoinDCX prices. Not for sharing.";
    api.state.decisions[DECISION]!.passport.sharing_notice = line;
    renderScreen(<DecisionScreen decisionId={DECISION} />, api);
    expect(await screen.findByText(line)).toBeInTheDocument();
  });
});
