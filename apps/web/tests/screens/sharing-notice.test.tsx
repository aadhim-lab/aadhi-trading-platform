import type { Schemas } from "@aadhi/contracts";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CompareScreen } from "@/features/compare";
import { CostsScreen } from "@/features/costs";
import { HomeScreen } from "@/features/home";
import { InstrumentScreen, MarketsScreen } from "@/features/markets";
import { OrderDialog, OrdersCard } from "@/features/orders";
import { PortfolioScreen } from "@/features/portfolio";
import { ReportsScreen } from "@/features/reports";
import { TradeScreen } from "@/features/trade";
import { WatchScreen } from "@/features/watch";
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

  it("carries it on the ledger entries and settlement dates it is about", async () => {
    const api = createFakeApi();
    api.state.ledger[IDS.paper] = api.state.ledger[IDS.imported]!.map((entry, index) => ({ ...entry, sharing_notice: index === 0 ? LINE : null }));
    const trade: Schemas["Settlement"] = {
      trade_id: "trd_1",
      account_id: IDS.paper,
      instrument_id: IDS.instrument,
      side: "BUY",
      quantity: "10",
      trade_date: "2026-12-24",
      settlement_date: "2026-12-24",
      cycle: "T+0",
      basis: "ASSUMED",
      status: "SETTLED",
      cash: money("29500"),
      holidays_considered: false,
      simulated: true,
    };
    api.state.settlements = [{ ...trade, sharing_notice: LINE }, { ...trade, trade_id: "trd_2" }];
    renderScreen(<PortfolioScreen />, api);
    expect(within(await screen.findByRole("table", { name: "Ledger entries" })).getAllByText(LINE)).toHaveLength(1);
    expect(within(await screen.findByRole("table", { name: "Settlement dates" })).getAllByText(LINE)).toHaveLength(1);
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

  function restrictedPrices() {
    const api = createFakeApi();
    const { state } = api;
    state.sharingNotice = LINE;
    for (const item of [state.instruments, state.quotes].flat()) if (item.instrument_id === IDS.instrument) item.sharing_notice = LINE;
    return api;
  }

  it("carries it in the list of instruments, only on the one it is about", async () => {
    renderScreen(<MarketsScreen />, restrictedPrices());
    await userEvent.click(await screen.findByRole("button", { name: "Show every instrument" }));
    const table = within(await screen.findByRole("table", { name: "Instruments" }));
    expect(within((await table.findByRole("link", { name: /RELIANCE/ })).closest("tr")!).getByText(LINE)).toBeInTheDocument();
    expect(table.getAllByText(LINE)).toHaveLength(1);
  });

  it("carries it at the top of an instrument and under its chart", async () => {
    renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />, restrictedPrices());
    expect(await (await card("Price history")).findByText(LINE)).toBeInTheDocument();
    expect(screen.getAllByText(LINE)).toHaveLength(2);
  });

  it("carries it under the compared chart it is about", async () => {
    renderScreen(<CompareScreen initial={[IDS.instrument, IDS.crypto]} />, restrictedPrices());
    expect(await screen.findAllByText(LINE)).toHaveLength(1);
  });

  it("carries it in a watchlist", async () => {
    const api = restrictedPrices();
    const at = "2026-12-24T09:15:00Z";
    api.state.watchlists = [{ watchlist_id: "wls_1", name: "Daily", instrument_ids: [IDS.instrument, IDS.crypto], version: 1, created_at: at, updated_at: at }];
    renderScreen(<WatchScreen />, api);
    expect(await within(await screen.findByRole("list", { name: "Instruments in Daily" })).findAllByText(LINE)).toHaveLength(1);
  });

  it("carries it beside the price of the order ticket", async () => {
    renderScreen(<TradeScreen instrumentId={IDS.instrument} />, restrictedPrices());
    expect((await screen.findAllByText(LINE)).length).toBeGreaterThan(0);
  });

  it("carries it on the orders and in an order, once", async () => {
    const api = createFakeApi();
    const order = api.state.orders.find((item) => item.state === "FILLED")!;
    order.sharing_notice = LINE;
    for (const fill of order.fills ?? []) fill.sharing_notice = LINE;
    const list = renderScreen(<OrdersCard accountId={order.account_id} onOpen={() => {}} />, api);
    expect(within(await screen.findByRole("table", { name: "Orders" })).getAllByText(LINE)).toHaveLength(1);
    list.unmount();
    renderScreen(<OrderDialog orderId={order.order_id} onOpen={() => {}} onClose={() => {}} />, api);
    expect(await screen.findAllByText(LINE)).toHaveLength(1);
  });

  it("shows nothing when no figure is restricted", async () => {
    renderScreen(<PortfolioScreen />);
    await screen.findByRole("table", { name: "Positions" });
    expect(screen.queryByText(/Not for sharing/)).not.toBeInTheDocument();
  });
});
