import type { Schemas } from "@aadhi/contracts";
import { act, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { InstrumentScreen } from "@/features/markets";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const inr = (amount: string) => ({ amount, currency: "INR" });
// 500 units of a 310 call, bought at 8.05.
const PAYOFF: Schemas["ContractPayoff"] = {
  instrument_id: IDS.instrument,
  currency: "INR",
  units: "500",
  price: "8.05",
  price_as_of: "2026-12-23T06:00:30Z",
  underlying_price: "310",
  largest_loss: inr("4025"),
  break_even: "318.05",
  points: [
    { underlying_price: "248", change_pct: "-20.0", worth: inr("0"), result: inr("-4025") },
    { underlying_price: "310", change_pct: "0.0", worth: inr("0"), result: inr("-4025") },
    { underlying_price: "318.05", change_pct: "2.6", worth: inr("4025"), result: inr("0") },
    { underlying_price: "341", change_pct: "10.0", worth: inr("15500"), result: inr("11475") },
  ],
  data_source: "SYNTHETIC",
  simulated: true,
};
const TABLE = "Result of one lot by end price";

describe("what one lot comes to at its end (V3-29.03)", () => {
  function page(payoff: Schemas["ContractPayoff"] | null, over: Partial<Schemas["Instrument"]> = {}, prepare?: (api: ReturnType<typeof createFakeApi>) => void) {
    const api = createFakeApi();
    const terms: Partial<Schemas["Instrument"]> = { symbol: "SIMINDEX27JAN310CE", asset_class: "OPTION", option_type: "CALL", strike: "310", status: "ACTIVE", ...over };
    api.state.instruments = api.state.instruments.map((one) => (one.instrument_id === IDS.instrument ? { ...one, ...terms } : one));
    api.state.payoff = payoff;
    prepare?.(api);
    return { ...renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />, api), api };
  }

  it("shows the server's figures, the price paid, and that costs come on top", async () => {
    page(PAYOFF);
    const table = await screen.findByRole("table", { name: TABLE });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(4);
    expect(rows[0]).toHaveTextContent(/248.*20%.*4,025\.00/);
    expect(rows[1]).toHaveTextContent("310 (now)");
    expect(rows[2]).toHaveTextContent("318.05 (comes out even)");
    expect(rows[3]).toHaveTextContent(/341.*15,500\.00.*11,475\.00/);
    expect(screen.getByText(/bought at 8\.05 per unit/)).toBeInTheDocument();
    expect(screen.getByText("Largest loss").parentElement).toHaveTextContent("4,025.00");
    expect(screen.getByRole("img", { name: /Gain or loss of one lot of SIMINDEX27JAN310CE.*from 248 to 341/ })).toBeInTheDocument();
    expect(screen.getByText(/Before charges and tax/)).toHaveTextContent("not a forecast");
  });

  it("draws nothing without a current asking price, and says so", async () => {
    page({ ...PAYOFF, units: null, price: null, price_as_of: null, largest_loss: null, break_even: null, points: [] });
    expect(await screen.findByText(/There is no current asking price/)).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: TABLE })).not.toBeInTheDocument();
    expect(screen.queryByRole("img", { name: /Gain or loss/ })).not.toBeInTheDocument();
  });

  it("says so when no end price comes out even", async () => {
    page({ ...PAYOFF, break_even: null, points: PAYOFF.points.slice(0, 2) });
    expect(await screen.findByText("No end price")).toBeInTheDocument();
    expect(screen.getByRole("table", { name: TABLE })).toBeInTheDocument();
    expect(screen.queryByText(/comes out even/)).not.toBeInTheDocument();
  });

  it("says when it could not be loaded", async () => {
    page(PAYOFF, {}, (api) => api.failNext("GET", `/v1/markets/instruments/${IDS.instrument}/payoff`, { status: 400, code: "VALIDATION_FAILED" }));
    expect(await screen.findByText(/Could not load the result at the end/)).toBeInTheDocument();
  });

  it("keeps the figures when a refresh fails, and says that they are older", async () => {
    const { api, queryClient } = page(PAYOFF);
    await screen.findByRole("table", { name: TABLE });
    api.failNext("GET", `/v1/markets/instruments/${IDS.instrument}/payoff`, { status: 400, code: "VALIDATION_FAILED" });
    await act(() => queryClient.refetchQueries({ queryKey: ["contract-payoff"] }));
    expect(await screen.findByText(/These figures are older/)).toBeInTheDocument();
    expect(screen.getByRole("table", { name: TABLE })).toBeInTheDocument();
  });

  it("is neither shown nor asked for on a share or an ended contract", async () => {
    for (const over of [{ asset_class: "EQUITY" as const, option_type: null, strike: null }, { status: "DELISTED" as const }]) {
      const { api } = page(PAYOFF, over);
      await screen.findAllByText("Latest price");
      expect(screen.queryByText("What one lot comes to at its end")).not.toBeInTheDocument();
      expect(api.requests.some((item) => item.path.endsWith("/payoff"))).toBe(false);
    }
  });
});

describe("what is on offer (V3-29.02)", () => {
  function quoted(sizes: Partial<Schemas["Quote"]>) {
    const api = createFakeApi();
    api.state.quotes = [{ ...api.state.quotes[0]!, instrument_id: IDS.instrument, ...sizes }];
    renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />, api);
  }

  it("shows the size at the best prices and says that nothing deeper is known", async () => {
    quoted({ bid_size: "1500", ask_size: "500" });
    expect(await screen.findByText("Size 1,500")).toBeInTheDocument();
    expect(screen.getByText("Size 500")).toBeInTheDocument();
    expect(screen.getByText(/Prices further away are not in this feed/)).toBeInTheDocument();
  });

  it("invents no size when the feed gives none", async () => {
    quoted({ bid_size: null, ask_size: null });
    expect(await screen.findByText(/does not say how much is on offer/)).toBeInTheDocument();
    expect(screen.queryByText(/^Size /)).not.toBeInTheDocument();
  });

  it("blames no feed when nobody bids or asks", async () => {
    quoted({ bid: null, ask: null, bid_size: null, ask_size: null });
    await screen.findByText("Latest price");
    await screen.findByText("Volume");
    expect(screen.queryByText(/on offer/)).not.toBeInTheDocument();
  });
});
