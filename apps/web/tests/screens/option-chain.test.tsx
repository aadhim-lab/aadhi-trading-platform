import type { Schemas } from "@aadhi/contracts";
import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { InstrumentScreen } from "@/features/markets";
import { TradeScreen } from "@/features/trade";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const leg = (name: string, more: Partial<Schemas["OptionLeg"]> = {}): Schemas["OptionLeg"] => ({
  instrument_id: `ins_${name}`,
  symbol: name,
  bid: "7.95",
  ask: "8.05",
  last: "8",
  delta: "0.55",
  gamma: "0.02",
  theta: "-0.09",
  vega: "0.31",
  ...more,
});

const CHAIN: Schemas["OptionChain"] = {
  underlying_instrument_id: IDS.instrument,
  underlying_price: "310.05",
  currency: "INR",
  expiry: "2027-01-28T10:00:00Z",
  expiries: [
    { day: "2027-01-28", expires_at: "2027-01-28T10:00:00Z" },
    { day: "2027-02-25", expires_at: "2027-02-25T10:00:00Z" },
  ],
  lot_size: "500",
  future_instrument_id: "ins_future",
  future_price: "311.20",
  volatility: "0.2",
  interest_rate: "0.065",
  as_of: "2026-12-28T09:59:00Z",
  rows: [{ strike: "310", call: leg("C310"), put: leg("P310", { delta: "-0.45", bid: null }) }],
  data_source: "SYNTHETIC",
  simulated: true,
};

const inr = (amount: string) => ({ amount, currency: "INR" });
const LIMITS: Schemas["RiskPolicy"] = {
  policy_id: "rpl_01jg2m4t6y8a0c2e4g6j8m0p2r",
  account_id: IDS.paper,
  version: 1,
  limits: {
    max_order_notional: inr("100000"),
    max_position_notional: inr("300000"),
    max_gross_exposure: inr("900000"),
    max_daily_loss: inr("25000"),
    max_drawdown_pct: "10",
    max_leverage: "1.5",
  },
  effective_from: "2026-12-24T09:15:00Z",
  created_by: IDS.user,
};

describe("futures and options (V3-02.03, V3-02.04)", () => {
  it("shows the chain with its Greeks, exact and marked simulated, and says what can be lost", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.optionChain = CHAIN;
    renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />, api);
    const calls = await screen.findByRole("table", { name: "Calls by strike" });
    const row = within(calls).getByRole("link", { name: "310 call" });
    expect(row).toHaveAttribute("href", "/markets/ins_C310");
    for (const figure of ["7.95", "8.05", "0.55", "0.02", "−0.09", "0.31"]) {
      expect(within(calls).getByText(figure)).toBeInTheDocument();
    }
    expect(screen.getByRole("link", { name: "Open the future" })).toHaveAttribute("href", "/markets/ins_future");
    expect(screen.getByText(/can lose everything paid for it/)).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Kind"), "put");
    const puts = await screen.findByRole("table", { name: "Puts by strike" });
    expect(within(puts).getByRole("link", { name: "310 put" })).toHaveAttribute("href", "/markets/ins_P310");
    expect(within(puts).getByText("−0.45")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Expiry"), "2027-02-25");
    await screen.findByRole("table", { name: "Puts by strike" });
    const asked = api.requests.filter((item) => item.path.endsWith("/option-chain")).at(-1)!;
    expect(asked.query.get("expiry")).toBe("2027-02-25");
  });

  it("shows nothing about options for an instrument that has none", async () => {
    renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />);
    expect(await screen.findByText("Trading rules")).toBeInTheDocument();
    expect(screen.queryByText("Futures and options")).not.toBeInTheDocument();
  });

  it("states the most an order can lose before it can be placed, in place of the platform's own rule", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.policies[IDS.paper] = LIMITS;
    api.state.contractRisk = {
      largest_loss: inr("155000.00"),
      margin: inr("18600.00"),
      margin_in_total: inr("20100.00"),
      free_cash: inr("480000.00"),
      basis: "ASSUMED",
      version: "sim-margin@2026-12-28",
      simulated: true,
    };
    renderScreen(<TradeScreen instrumentId={IDS.instrument} />, api);
    await user.type(await screen.findByLabelText("Quantity"), "10");
    await user.type(await screen.findByLabelText("Limit price (INR)"), "2450.50");
    await user.click(screen.getByRole("button", { name: "Review order" }));
    const dialog = await screen.findByRole("dialog", { name: "Review your order" });
    const worst = within(dialog).getByText("The most this order can lose").parentElement!;
    expect(within(worst).getByText("₹1,55,000.00")).toBeInTheDocument();
    expect(within(dialog).getByText("₹18,600.00")).toBeInTheDocument();
    expect(within(dialog).getByText(/A loss can be larger than the margin/)).toBeInTheDocument();
    expect(within(dialog).getByText(/an assumption of this simulation/)).toBeInTheDocument();
    expect(within(dialog).queryByText("Own money this order ties up")).not.toBeInTheDocument();
    expect(api.requests.some((item) => item.path === "/v1/orders" && item.method === "POST")).toBe(false);
  });

  it("keeps the last figures with their time when a refresh fails, and shows the last price of a closed market", async () => {
    const api = createFakeApi();
    api.state.optionChain = { ...CHAIN, rows: [{ strike: "310", call: leg("C310", { bid: null, ask: null, last: "8.4" }), put: null }] };
    const { queryClient } = renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />, api);
    const calls = await screen.findByRole("table", { name: "Calls by strike" });
    expect(within(calls).getByText("8.4")).toBeInTheDocument();
    expect(screen.getByText(/310.05.*As of|As of.*2026/)).toBeInTheDocument();
    api.failNext("GET", `/v1/markets/instruments/${IDS.instrument}/option-chain`, { status: 400, code: "VALIDATION_FAILED" });
    await act(() => queryClient.refetchQueries({ queryKey: ["option-chain"] }));
    expect(await screen.findByText(/newest prices could not be loaded/)).toBeInTheDocument();
    expect(within(calls).getByText("8.4")).toBeInTheDocument();
  });

  it("does not show the figures of one expiry under the date of another", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.optionChain = CHAIN;
    renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />, api);
    await screen.findByRole("table", { name: "Calls by strike" });
    const answer = api.handle;
    api.handle = (request) => (request.url.includes("/option-chain?expiry=") ? new Promise(() => undefined) : answer(request));
    await user.selectOptions(screen.getByLabelText("Expiry"), "2027-02-25");
    expect(await screen.findByText("Loading the prices of this expiry")).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Calls by strike" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Open the future" })).not.toBeInTheDocument();
  });

  it("leads back to the nearest expiry when the chosen one cannot be loaded", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.optionChain = CHAIN;
    renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />, api);
    await screen.findByRole("table", { name: "Calls by strike" });
    api.failNext("GET", `/v1/markets/instruments/${IDS.instrument}/option-chain`, { status: 400, code: "VALIDATION_FAILED" });
    await user.selectOptions(screen.getByLabelText("Expiry"), "2027-02-25");
    await user.click(await screen.findByRole("button", { name: "Show the nearest expiry" }));
    expect(await screen.findByRole("table", { name: "Calls by strike" })).toBeInTheDocument();
  });

  it("says that the largest loss of a contract cannot be worked out, instead of showing the platform's own rule", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.policies[IDS.paper] = LIMITS;
    api.state.instruments = api.state.instruments.map((one) => (one.instrument_id === IDS.instrument ? { ...one, asset_class: "OPTION" } : one));
    renderScreen(<TradeScreen instrumentId={IDS.instrument} />, api);
    await user.type(await screen.findByLabelText("Quantity"), "10");
    await user.type(await screen.findByLabelText("Limit price (INR)"), "2450.50");
    await user.click(screen.getByRole("button", { name: "Review order" }));
    const dialog = await screen.findByRole("dialog", { name: "Review your order" });
    expect(await within(dialog).findByText(/cannot be worked out now/)).toBeInTheDocument();
    expect(within(dialog).queryByText("Own money this order ties up")).not.toBeInTheDocument();
  });
});
