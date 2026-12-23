import type { Schemas } from "@aadhi/contracts";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { OpportunitiesScreen, OpportunityScreen } from "@/features/opportunities";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const money = (amount: string) => ({ amount, currency: "INR" });

function evidence(id: string, more: Partial<Schemas["OpportunityCandidate"]>, reason: string): Schemas["DecisionEvidence"] {
  return {
    candidate: {
      candidate_id: id,
      decision_id: "dec_1",
      tenant_id: IDS.tenant,
      account_scope: IDS.paper,
      strategy_version: "stv_1",
      instrument_ids: [IDS.instrument],
      venue_ids: ["NSE"],
      side: "BUY",
      quantity: "10",
      observation_time: "2026-12-24T09:15:00Z",
      expiry_time: "2026-12-24T09:20:00Z",
      policy_version: "1",
      eligibility_status: "ELIGIBLE",
      decision_code: "PROPOSED",
      decision_reason: "OK",
      candidate_hash: "a".repeat(64),
      trace_id: "t",
      mode: "PAPER",
      simulated: true,
      ...more,
    },
    plain_reason: reason,
    simulated: true,
  };
}

const proposed = evidence(
  "cnd_1",
  {
    gross_edge: money("300.00"),
    cost_breakdown: { currency: "INR", brokerage: "20.00", spread: "5.05", total: "25.05" },
    net_edge: money("274.95"),
    conservative_net_edge: money("120.10"),
  },
  "Proposed to risk. Nothing is approved until the risk service decides.",
);
const declined = evidence(
  "cnd_2",
  {
    decision_code: "NO_TRADE",
    decision_reason: "INCOMPLETE_EVIDENCE",
    reason_codes: ["INCOMPLETE_EVIDENCE", "LOW_CONFIDENCE"],
    absences: [{ field: "confidence", reason: "NOT_PROVIDED" }],
  },
  "No trade.",
);

function api() {
  const fake = createFakeApi();
  fake.state.accounts = fake.state.accounts.filter((account) => account.account_id === IDS.paper);
  fake.state.opportunities = [proposed, declined];
  return fake;
}

describe("opportunities (V3-13.16)", () => {
  it("lists declined ideas beside proposed ones, and filters by decision", async () => {
    const user = userEvent.setup();
    renderScreen(<OpportunitiesScreen />, api());
    const table = await screen.findByRole("table", { name: "Opportunities" });
    expect(within(table).getByText("Sent to the risk check")).toBeInTheDocument();
    expect(within(table).getByText("Something needed for the decision was missing")).toBeInTheDocument();
    expect(within(table).getByText("Not worked out")).toBeInTheDocument();
    expect(screen.getByText(/not results and not a promise/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Decision"), "NO_TRADE");
    const filtered = await screen.findByRole("table", { name: "Opportunities" });
    expect(within(filtered).queryByText("Sent to the risk check")).not.toBeInTheDocument();
  });

  it("breaks the costs down and says a proposal is not an approval", async () => {
    renderScreen(<OpportunityScreen candidateId="cnd_1" />, api());
    expect(await screen.findByText(/Nothing is approved until the risk service decides/)).toBeInTheDocument();
    expect(screen.getByText("₹5.05")).toBeInTheDocument();
    expect(screen.getByText("₹25.05")).toBeInTheDocument();
    expect(screen.getByText("₹120.10")).toBeInTheDocument();
    expect(screen.queryByText("Slippage")).not.toBeInTheDocument();
    expect(screen.getByText("Simulated")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "See the signed decision record" })).toHaveAttribute("href", "/decisions/dec_1");
  });

  it("names every reason and everything that was missing", async () => {
    renderScreen(<OpportunityScreen candidateId="cnd_2" />, api());
    expect(await screen.findByText("Confidence is too low")).toBeInTheDocument();
    expect(screen.getByText("Confidence: Not in the source")).toBeInTheDocument();
    expect(screen.getAllByText("Not worked out").length).toBeGreaterThan(3);
  });
});
