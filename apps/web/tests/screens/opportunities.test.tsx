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

function frozen(intact: boolean): Schemas["OpportunitySnapshot"] {
  const id = `features:${"b".repeat(64)}`;
  return {
    feature_snapshot_id: id,
    candidate_id: "cnd_1",
    decision_id: "dec_1",
    snapshot: {
      schema_version: "feature-snapshot@1",
      tenant_id: IDS.tenant,
      candidate_id: "cnd_1",
      decision_id: "dec_1",
      observed_at: "2026-12-24T09:15:00Z",
      known_at: "2026-12-24T09:15:01Z",
      inputs: {
        account_id: IDS.paper,
        strategy_version: "stv_1",
        instrument_id: IDS.instrument,
        venue_id: "NSE",
        asset_class: "EQUITY",
        side: "BUY",
        quantity: "10",
        currency: "INR",
        observation_time: "2026-12-24T09:15:00Z",
        expiry_time: "2026-12-24T09:20:00Z",
        mode: "PAPER",
      },
      policy: { version: "voro-policy@1" },
      cost_schedule_version: "paper-assumed@1",
      missing: [{ field: "tested_trades", reason: "NOT_PROVIDED" }],
      simulated: true,
    },
    checks: [
      { name: "CONTENT", result: "PASSED", detail: "The copy still has the hash it was frozen under." },
      {
        name: "SIGNED_RECORD",
        result: intact ? "PASSED" : "FAILED",
        detail: intact ? "The signed record of the decision names this copy." : "The signed record of the decision does not name this copy.",
      },
    ],
    intact,
    simulated: true,
  };
}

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

  it("says why each empty field of the record is empty (V3-09.24)", async () => {
    const user = userEvent.setup();
    const fake = api();
    fake.state.opportunities = [
      { ...proposed, empty_fields: [{ field: "benchmark_ref", reason: "NOT_PROVIDED" }, { field: "funding_rate", reason: "NOT_APPLICABLE" }] },
    ];
    renderScreen(<OpportunityScreen candidateId="cnd_1" />, fake);
    await user.click(await screen.findByText("What this record does not have, and why"));
    expect(screen.getByText("What it is measured against: Not in the source")).toBeVisible();
    expect(screen.getByText("Funding rate: Does not apply")).toBeVisible();
  });

  it("says what was kept when it was decided, and that it is unchanged (V3-06.18)", async () => {
    const fake = api();
    fake.state.snapshots = { cnd_1: frozen(true) };
    renderScreen(<OpportunityScreen candidateId="cnd_1" />, fake);
    expect(await screen.findByText(/checked just now against the signed record and has not changed/)).toBeInTheDocument();
    expect(screen.getByText("voro-policy@1")).toBeInTheDocument();
    expect(screen.getByText("paper-assumed@1")).toBeInTheDocument();
    expect(screen.getByText("None. The forecast came with the idea.")).toBeInTheDocument();
    expect(screen.queryByText(/Do not rely on it/)).not.toBeInTheDocument();
  });

  it("warns when the copy is not the one that was signed, and says why", async () => {
    const fake = api();
    fake.state.snapshots = { cnd_1: frozen(false) };
    renderScreen(<OpportunityScreen candidateId="cnd_1" />, fake);
    expect(await screen.findByText("The copy does not match the signed record. Do not rely on it.")).toBeInTheDocument();
    expect(screen.getByText("The signed record of the decision does not name this copy.")).toBeInTheDocument();
    expect(screen.queryByText("The copy still has the hash it was frozen under.")).not.toBeInTheDocument();
  });

  it("says so when an idea is older than the copies", async () => {
    renderScreen(<OpportunityScreen candidateId="cnd_1" />, api());
    expect(await screen.findByText("No copy was kept. This was decided before copies were made.")).toBeInTheDocument();
  });
});
