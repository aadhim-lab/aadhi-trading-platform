import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { PriceGapWatchCard } from "@/features/price-gap-watch";
import { createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const T0 = "2026-12-24T09:15:00Z";
const way: Schemas["PriceGapWay"] = { coin: "SOL", buy_venue: "COINDCX", buy_currency: "USDT", sell_venue: "COINDCX", sell_currency: "INR" };
const seen: Schemas["PriceGapSeen"] = { way, gap_pct: "0.34", costs_pct: "3.8", net_pct: "-3.46" };
const watch: Schemas["PriceGapWatch"] = {
  available: true,
  watch_only: true,
  started_at: T0,
  as_of: T0,
  looks: 900,
  asked_pct: "0.55",
  best_now: [seen],
  days: [{ date: "2026-12-31", looks: 900, ways: 640, looks_with_something_left: 2, best: seen }],
  picks: [{ way, picked_at: T0, picked_net_pct: "0.7", days_since: 4, tries: 12, average_net_pct: "-0.4", worst_net_pct: "-2", verdict: "DID_NOT_HOLD_UP" }],
  removed_picks: 7,
  picks_full: true,
  statement: "Nothing was traded.",
  sharing_notice: "Contains figures derived from CoinDCX prices. Not for sharing.",
};

const found = (state: Schemas["PriceGapWatch"]) => {
  const api = createFakeApi();
  api.state.priceGapWatch = state;
  return api;
};

describe("the watch on real price gaps (V3-22.06)", () => {
  it("shows the best ways round also when they lose, and what new days said about the picked ones", async () => {
    renderScreen(<PriceGapWatchCard />, found(watch));
    expect(await screen.findByRole("heading", { name: "Real price gaps, watched only" })).toBeInTheDocument();
    expect(screen.getAllByText("SOL: buy through USDT on CoinDCX, sell in rupees on CoinDCX").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Did not hold up").length).toBeGreaterThan(0);
    expect(screen.getByText(/Not for sharing/)).toBeInTheDocument();
    expect(screen.getByText("No orders")).toBeInTheDocument();
    expect(screen.getByText(/7 more were picked earlier/)).toBeInTheDocument();
    expect(screen.getByText(/The list is full/)).toBeInTheDocument();
  });

  it("says that nothing was picked", async () => {
    renderScreen(<PriceGapWatchCard />, found({ ...watch, picks: [] }));
    expect(await screen.findByText(/None so far/)).toBeInTheDocument();
  });

  it("shows nothing to a workspace that may not see the prices", async () => {
    const { api } = renderScreen(<PriceGapWatchCard />);
    await waitFor(() => expect(api.requests.some((request) => request.path === "/v1/markets/price-gap-watch")).toBe(true));
    expect(screen.queryByRole("heading")).not.toBeInTheDocument();
  });
});
