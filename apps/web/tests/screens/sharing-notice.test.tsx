import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CostsScreen } from "@/features/costs";
import { HomeScreen } from "@/features/home";
import { PortfolioScreen } from "@/features/portfolio";
import { ReportsScreen } from "@/features/reports";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const LINE = "Contains figures derived from CoinDCX prices. Not for sharing.";
const money = (amount: string) => ({ amount, currency: "INR" });

function restricted() {
  const api = createFakeApi();
  const { state } = api;
  state.portfolios[IDS.paper]!.sharing_notice = LINE;
  state.positions[IDS.paper]![0]!.sharing_notice = LINE;
  state.reports = [{ report_id: "rpt_1", kind: "TRADES", format: "CSV", account_id: IDS.paper, status: "READY", download_url: "/v1/reports/rpt_1/content", created_at: "2026-12-01T00:00:00Z", simulated: true, sharing_notice: LINE }];
  const costs = { currency: "INR", total: "10" };
  state.costSummaries[IDS.paper] = {
    account_id: IDS.paper, orders: 1, denominator_policy: "Every order is counted.", simulated: true, sharing_notice: LINE,
    totals: [{ currency: "INR", turnover: "1000", explicit_costs: costs, explicit_cost_bps: "100", orders_without_costs: 0 }],
    cohorts: [{ cohort: "COINDCX CRYPTO_SPOT BUY INR", orders: 1, orders_without_costs: 0, fill_rate: null, turnover: money("1000") }],
  };
  state.costReports[IDS.paper] = [
    { tca_id: "tca_1", subject_id: "ord_1", account_id: IDS.paper, stage: "EXECUTION_OBSERVED", coverage: "FILL_ONLY", side: "BUY", intended_quantity: "1", executed_quantity: "1", explicit_costs: costs, cost_source: "RECORDED", turnover: money("1000"), implementation_shortfall: null, implementation_shortfall_bps: null, calculated_at: "2026-12-24T09:15:00Z", model_version: "tca-1", simulated: true, sharing_notice: LINE },
  ];
  return api;
}

const card = async (name: string) => within((await screen.findByRole("heading", { name })).closest("section")!);

describe("figures a price provider does not allow to be shared (V3-14.05)", () => {
  it("carries the provider's line on the portfolio and on each position", async () => {
    renderScreen(<PortfolioScreen />, restricted());
    expect(await (await card("Summary")).findByText(LINE)).toBeInTheDocument();
    expect(within(await screen.findByRole("table", { name: "Positions" })).getByText(LINE)).toBeInTheDocument();
  });

  it("carries it on the home screen", async () => {
    renderScreen(<HomeScreen />, restricted());
    expect(await (await card("Account value")).findByText(LINE)).toBeInTheDocument();
  });

  it("carries it beside a report's file", async () => {
    renderScreen(<ReportsScreen />, restricted());
    expect(within(await screen.findByRole("table", { name: "Your reports" })).getByText(LINE)).toBeInTheDocument();
  });

  it("carries it on the costs, their groups, each order and its details", async () => {
    renderScreen(<CostsScreen />, restricted());
    expect(await (await card("What trading cost")).findByText(LINE)).toBeInTheDocument();
    expect((await card("Comparable groups")).getByText(LINE)).toBeInTheDocument();
    const orders = within(await screen.findByRole("table", { name: "Cost of each order" }));
    expect(orders.getByText(LINE)).toBeInTheDocument();
    await userEvent.click(orders.getByRole("button", { name: "Details" }));
    expect(within(await screen.findByRole("dialog")).getByText(LINE)).toBeInTheDocument();
  });

  it("shows nothing when no figure is restricted", async () => {
    renderScreen(<PortfolioScreen />);
    await screen.findByRole("table", { name: "Positions" });
    expect(screen.queryByText(/Not for sharing/)).not.toBeInTheDocument();
  });
});
