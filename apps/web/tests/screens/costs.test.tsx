import type { Schemas } from "@aadhi/contracts";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CostsScreen } from "@/features/costs";
import { brand } from "@/lib/brand";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const schedule: Schemas["FeeScheduleRef"] = {
  version: "zerodha-equity@2026-12-23",
  basis: "SOURCED",
  source_url: "https://zerodha.com/charges",
  retrieved_on: "2026-12-23",
  description: "Published charges. Not confirmed by the account owner.",
};
const money = (amount: string) => ({ amount, currency: "INR" });

function report(more: Partial<Schemas["TcaReport"]>): Schemas["TcaReport"] {
  return {
    tca_id: "tca_1",
    subject_id: "trd_1",
    account_id: IDS.imported,
    instrument_id: IDS.instrument,
    stage: "EXECUTION_OBSERVED",
    coverage: "FILL_ONLY",
    side: "BUY",
    intended_quantity: "10",
    executed_quantity: "10",
    explicit_costs: { currency: "INR", brokerage: "0", exchange_fees: "0.72", taxes: "23.45", stamp_duty: "3.50", total: "27.67" },
    cost_source: "SCHEDULE_ESTIMATE",
    fee_schedule: schedule,
    turnover: money("23315"),
    implementation_shortfall: null,
    implementation_shortfall_bps: null,
    assumptions: ["Bought and sold on one day is taken as intraday."],
    absences: [{ field: "implementation_shortfall", reason: "NOT_PROVIDED" }],
    first_executed_at: "2026-11-03T03:50:15Z",
    calculated_at: "2026-12-24T09:15:00Z",
    model_version: "tca-1",
    simulated: false,
    ...more,
  };
}

function summary(more: Partial<Schemas["TcaSummary"]>): Schemas["TcaSummary"] {
  return {
    account_id: IDS.imported,
    orders: 1,
    denominator_policy: "Every order is counted.",
    notice: "This is a record of what trading cost.",
    totals: [
      {
        currency: "INR",
        turnover: "23315",
        explicit_costs: { currency: "INR", brokerage: "0", taxes: "23.45", total: "27.67" },
        explicit_cost_bps: "11.87",
        orders_without_costs: 0,
        estimated_costs: "27.67",
      },
    ],
    cohorts: [{ cohort: "NSE EQUITY BUY DELIVERY INR", orders: 1, orders_without_costs: 0, fill_rate: null, turnover: money("23315"), explicit_cost_bps: "11.87", total_explicit_costs: money("27.67") }],
    fee_schedules: [schedule],
    simulated: false,
    ...more,
  };
}

function show(reports: Schemas["TcaReport"][], totals: Schemas["TcaSummary"]) {
  const api = createFakeApi();
  api.state.accounts = api.state.accounts.filter((account) => account.account_id === IDS.imported);
  api.state.costReports[IDS.imported] = reports;
  api.state.costSummaries[IDS.imported] = totals;
  return renderScreen(<CostsScreen />, api);
}

describe("costs screen (V3-28.10)", () => {
  it("puts the source and the rates beside every estimated charge", async () => {
    show([report({})], summary({}));
    const table = await screen.findByRole("table", { name: "Cost of each order" });
    expect(within(table).getByText("₹27.67")).toBeInTheDocument();
    expect(within(table).getByText("Estimate, not confirmed")).toBeInTheDocument();
    expect(within(table).getByText("zerodha-equity@2026-12-23")).toBeInTheDocument();
    expect(within(table).getByText("Not in the source")).toBeInTheDocument();
    const card = screen.getByRole("heading", { name: "What trading cost" }).closest("section")!;
    expect(within(card).getByText(/of this is an estimate, not confirmed/)).toBeInTheDocument();
    expect(within(card).getByText("Read from a public page, not confirmed by you")).toBeInTheDocument();
    expect(within(card).getByRole("link", { name: "Open the published rates" })).toHaveAttribute("rel", "noopener noreferrer");
    expect(within(card).queryByText(brand.simulatedLabel)).not.toBeInTheDocument();
  });

  it("breaks one order down with what was assumed", async () => {
    const user = userEvent.setup();
    show([report({})], summary({}));
    await user.click((await screen.findAllByRole("button", { name: "Details" }))[0]!);
    const dialog = screen.getByRole("dialog", { name: "What this order cost" });
    expect(within(dialog).getByText("Exchange charges").nextElementSibling).toHaveTextContent("₹0.72");
    expect(within(dialog).getByText("Bought and sold on one day is taken as intraday.")).toBeInTheDocument();
    expect(within(dialog).getByText("Estimate, not confirmed")).toBeInTheDocument();
    // A charge the source does not give is left out, not shown as zero.
    expect(within(dialog).queryByText("Funding, borrowing and interest")).not.toBeInTheDocument();
  });

  it("never shows unknown charges as zero, though the service sends a zero total", async () => {
    show(
      [report({ cost_source: "NONE", fee_schedule: null, explicit_costs: { currency: "INR", total: "0" } })],
      summary({
        totals: [{ currency: "INR", turnover: "23315", explicit_costs: { currency: "INR", total: "0" }, explicit_cost_bps: null, estimated_costs: "0", orders_without_costs: 1 }],
        cohorts: [{ cohort: "MCX", orders: 1, orders_without_costs: 1, fill_rate: null, turnover: money("23315"), explicit_cost_bps: null, total_explicit_costs: money("0") }],
        fee_schedules: [],
      }),
    );
    const table = await screen.findByRole("table", { name: "Cost of each order" });
    expect(within(table).getAllByText("Not known")).toHaveLength(2);
    await screen.findByRole("table", { name: "Comparable groups" });
    expect(screen.queryByText("₹0.00")).not.toBeInTheDocument();
  });

  it("says how many orders a total leaves out", async () => {
    const base = summary({});
    show(
      [report({})],
      summary({
        orders: 3,
        totals: [{ ...base.totals![0]!, orders_without_costs: 2 }],
        cohorts: [{ ...base.cohorts[0]!, orders: 2, orders_without_costs: 1 }],
      }),
    );
    expect(await screen.findByText("2 orders with unknown charges are not included.")).toBeInTheDocument();
    const groups = screen.getByRole("table", { name: "Comparable groups" });
    expect(within(groups).getByText("1 order with unknown charges is not included.")).toBeInTheDocument();
    expect(within(groups).getByText("₹27.67")).toBeInTheDocument();
  });

  it("marks paper costs as simulated and links only to web addresses", async () => {
    show(
      [report({ simulated: true, cost_source: "RECORDED", fee_schedule: null, implementation_shortfall_bps: "4.2" })],
      summary({ simulated: true, fee_schedules: [{ ...schedule, source_url: "javascript:alert(1)" }] }),
    );
    const table = await screen.findByRole("table", { name: "Cost of each order" });
    expect(within(table).getByText(brand.simulatedLabel)).toBeInTheDocument();
    expect(within(table).getByText("Recorded with the fill")).toBeInTheDocument();
    expect(within(table).getByText("4.2")).toBeInTheDocument();
    await screen.findByText("zerodha-equity@2026-12-23");
    expect(screen.queryByRole("link", { name: "Open the published rates" })).not.toBeInTheDocument();
  });
});
