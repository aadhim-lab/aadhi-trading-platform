import type { Schemas } from "@aadhi/contracts";
import { fireEvent, screen, within } from "@testing-library/react";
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

  it("shows every line of the total, and which costs only some trades have (V3-09.17)", async () => {
    const user = userEvent.setup();
    const fake = api();
    fake.state.opportunities = [
      evidence(
        "cnd_1",
        {
          cost_breakdown: { currency: "INR", brokerage: "20.00", funding: "1.50", execution_failure: "0.35", total: "21.85" },
          cost_coverage: [
            { component: "BORROW", applies: true, reason: "SHORT_SALE", amount: "1.50" },
            { component: "FX", applies: false, reason: "SETTLES_IN_THE_SAME_CURRENCY", amount: "0" },
          ],
        },
        "Proposed to risk.",
      ),
    ];
    renderScreen(<OpportunityScreen candidateId="cnd_1" />, fake);
    expect((await screen.findByText("Allowance for sending the order again")).closest("div")).toHaveTextContent("₹0.35");
    // One line of the total holds all three, so its name must not say that only funding was charged.
    expect(screen.getByText("Funding, borrowing and interest").closest("div")).toHaveTextContent("₹1.50");
    await user.click(screen.getByText("Costs that only some trades have"));
    expect(screen.getByText("These amounts are already in the total above.")).toBeInTheDocument();
    expect(screen.getByText("What is sold has to be borrowed").closest("div")).toHaveTextContent("₹1.50");
    expect(screen.getByText("There is no conversion to another currency").closest("div")).toHaveTextContent("Does not apply");
  });

  it("shows the three scenarios only together with the statement that they are no forecast of profit (V3-09.12)", async () => {
    const fake = api();
    const statement = "A measure for comparing candidates. It is not a forecast of profit, not a guarantee and not an approval.";
    const scenario = (name: Schemas["OpportunityScenario"]["name"], price: string, amount: string) => ({ name, price, net_edge: money(amount), net_edge_rate: "0" });
    fake.state.opportunities = [
      evidence(
        "cnd_1",
        {
          opportunity_score: {
            version: "voro-score@1",
            score: "0.0012345678",
            scenarios: [scenario("ADVERSE", "2900", "-75.05"), scenario("EXPECTED", "2980", "274.95"), scenario("FAVOURABLE", "3010.5", "579.95")],
            confidence: "0.7",
            liquidity_headroom: "0.85",
            statement,
          },
        },
        "Proposed to risk.",
      ),
      declined,
    ];
    const shown = renderScreen(<OpportunityScreen candidateId="cnd_1" />, fake);
    const card = within((await screen.findByRole("heading", { name: "At three prices of the forecast" })).closest("section")!);
    expect(card.getByText(statement)).toBeInTheDocument();
    expect(card.getByText("Unfavourable end of the forecast").closest("div")).toHaveTextContent(/Price 2,900.*75\.05/);
    expect(card.getByText("Favourable end of the forecast").closest("div")).toHaveTextContent("₹579.95");
    expect(card.getByText("0.0012345678")).toBeInTheDocument();
    shown.unmount();
    renderScreen(<OpportunityScreen candidateId="cnd_2" />, fake);
    await screen.findByText("Confidence is too low");
    expect(screen.queryByRole("heading", { name: "At three prices of the forecast" })).not.toBeInTheDocument();
  });

  it("lets the person enter the exchange rate an idea lacked, where it says so (V3-09.17)", async () => {
    const user = userEvent.setup();
    const fake = api();
    const other = { currency: "USDT", settlement_currency: "INR" };
    fake.state.opportunities = [
      evidence("cnd_1", { ...other, decision_code: "NO_TRADE", decision_reason: "INCOMPLETE_EVIDENCE", absences: [{ field: "fx_quote", reason: "NOT_PROVIDED" }] }, "No trade."),
    ];
    renderScreen(<OpportunityScreen candidateId="cnd_1" />, fake);
    expect(await screen.findByText(/in USDT and the account settles in INR/)).toHaveTextContent("No rate between them had been entered");
    expect(screen.getByText("Exchange rate of the account: Not in the source")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Enter a rate" }));
    await user.type(screen.getByLabelText("INR for 1 USDT"), "88.25");
    await user.click(screen.getByRole("button", { name: "Save rate" }));
    expect(await screen.findByText(/This decision stays as it was/)).toBeInTheDocument();
    const sent = fake.requests.find((item) => item.method === "POST" && item.path.endsWith("/fx-rates"));
    expect(sent?.path).toContain(IDS.paper);
    expect(sent?.body).toMatchObject({ from_currency: "USDT", rate: "88.25" });
  });

  it("refuses a comma in a rate, and says when a saved one is too old for new ideas (V3-09.17)", async () => {
    const user = userEvent.setup();
    const fake = api();
    fake.state.opportunities = [
      evidence("cnd_1", { currency: "USDT", settlement_currency: "INR", decision_code: "NO_TRADE", decision_reason: "INCOMPLETE_EVIDENCE", absences: [{ field: "fx_quote", reason: "NOT_PROVIDED" }] }, "No trade."),
    ];
    renderScreen(<OpportunityScreen candidateId="cnd_1" />, fake);
    await user.click(await screen.findByRole("button", { name: "Enter a rate" }));
    const rate = screen.getByLabelText("INR for 1 USDT");
    await user.type(rate, "88,25");
    expect(screen.getByText("Enter a number above zero, without commas.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save rate" })).toBeDisabled();
    await user.clear(rate);
    await user.type(rate, "88.25");
    fireEvent.change(screen.getByLabelText("Applies from"), { target: { value: "2020-01-01T10:00:00" } });
    await user.click(screen.getByRole("button", { name: "Save rate" }));
    expect(await screen.findByText(/more than four days ago\. New ideas need a newer one/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Enter a rate" })).toBeInTheDocument();
  });

  it("shows the rate an idea was costed at, and that nobody confirmed it (V3-09.17)", async () => {
    const fake = api();
    const quote = { bid: "88.25", ask: "88.25", as_of: "2026-12-24T09:00:00Z", basis: "RECORDED_RATE", origin: "USER_PROVIDED" } as const;
    fake.state.opportunities = [
      evidence("cnd_1", { currency: "USDT", settlement_currency: "INR", fx_quote: { ...quote, stale: false } }, "Proposed to risk."),
      evidence("cnd_2", { currency: "USDT", settlement_currency: "INR", fx_quote: { ...quote, stale: true }, decision_code: "NO_TRADE", decision_reason: "STALE_DATA" }, "No trade."),
    ];
    const shown = renderScreen(<OpportunityScreen candidateId="cnd_1" />, fake);
    expect((await screen.findByText("Exchange rate used")).closest("div")).toHaveTextContent("1 USDT = 88.25 INREntered by hand, not confirmed");
    expect(screen.queryByRole("button", { name: "Enter a rate" })).not.toBeInTheDocument();
    shown.unmount();
    renderScreen(<OpportunityScreen candidateId="cnd_2" />, fake);
    expect(await screen.findByText(/too old to decide on/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Enter a rate" })).toBeInTheDocument();
  });

  it("says why an order of that size cannot be placed", async () => {
    const fake = api();
    fake.state.opportunities = [
      evidence("cnd_1", { decision_code: "REJECTED", decision_reason: "INELIGIBLE", reason_codes: ["INELIGIBLE"], size_breaches: ["LOT_SIZE", "INVENTORY"] }, "Rejected."),
    ];
    renderScreen(<OpportunityScreen candidateId="cnd_1" />, fake);
    expect(await screen.findByText("The quantity is not a whole number of lots")).toBeInTheDocument();
    expect(screen.getByText("Less is held than would be sold")).toBeInTheDocument();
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
