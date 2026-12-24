import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { InstrumentScreen } from "@/features/markets";
import { WatchScreen } from "@/features/watch";
import { IDS, createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const T0 = "2026-12-24T09:15:00Z";

function withList(): FakeApi {
  const api = createFakeApi();
  api.state.watchlists = [{ watchlist_id: "wls_1", name: "Daily", instrument_ids: [IDS.instrument, IDS.crypto], version: 3, created_at: T0, updated_at: T0 }];
  return api;
}
const reached: Schemas["PriceAlert"] = {
  price_alert_id: "pal_1",
  user_id: IDS.user,
  instrument_id: IDS.instrument,
  symbol: "RELIANCE",
  venue: "NSE",
  condition: "ABOVE",
  price: "3000.00",
  currency: "INR",
  status: "TRIGGERED",
  created_at: T0,
  triggered_at: T0,
  triggered_price: "3000.55",
  data_source: "SYNTHETIC",
  simulated: true,
};

describe("watchlists (V3-04.02)", () => {
  it("shows a list with prices, and says so when one has none", async () => {
    renderScreen(<WatchScreen />, withList());
    const list = within(await screen.findByRole("list", { name: "Instruments in Daily" }));
    expect(await list.findByText("2,950.20")).toBeInTheDocument();
    expect(await list.findByText("No price")).toBeInTheDocument();
  });

  it("asks for every price of a long list, a hundred at a time", async () => {
    const api = withList();
    api.state.watchlists[0]!.instrument_ids = [...Array.from({ length: 149 }, (_, at) => `ins_${String(at).padStart(26, "0")}`), IDS.instrument];
    renderScreen(<WatchScreen />, api);
    expect(await screen.findByText("2,950.20")).toBeInTheDocument();
    const sizes = api.requests.filter((item) => item.path === "/v1/markets/quotes").map((item) => item.query.get("instrument_ids")!.split(",").length);
    expect(sizes.slice(0, 2).sort((a, b) => a - b)).toEqual([50, 100]);
  });

  it("creates a list, and reorders and removes with the version that was read", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<WatchScreen />, withList());
    await user.click(await screen.findByRole("button", { name: "Edit Daily" }));
    await user.click(screen.getByRole("button", { name: "Move item 2 up" }));
    await waitFor(() => expect(api.state.watchlists[0]).toMatchObject({ version: 4, instrument_ids: [IDS.crypto, IDS.instrument] }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Remove item 1" })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: "Remove item 1" }));
    await waitFor(() => expect(api.state.watchlists[0]!.instrument_ids).toEqual([IDS.instrument]));
    await user.click(screen.getByRole("button", { name: "New watchlist" }));
    await user.type(screen.getAllByLabelText("Name of the list")[0]!, "Crypto");
    await user.click(screen.getAllByRole("button", { name: "Save list" })[0]!);
    await waitFor(() => expect(api.state.watchlists).toHaveLength(2));
  });

  it("asks before deleting a list", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<WatchScreen />, withList());
    await user.click(await screen.findByRole("button", { name: "Edit Daily" }));
    await user.click(screen.getByRole("button", { name: "Delete this list" }));
    expect(api.state.watchlists).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Delete list" }));
    await waitFor(() => expect(api.state.watchlists).toHaveLength(0));
  });

  it("adds an instrument to a list from its own page", async () => {
    const user = userEvent.setup();
    const api = withList();
    api.state.watchlists[0]!.instrument_ids = [];
    renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />, api);
    await user.click(await screen.findByLabelText("Daily"));
    await waitFor(() => expect(api.state.watchlists[0]!.instrument_ids).toEqual([IDS.instrument]));
  });
});

describe("price alerts (V3-04.02)", () => {
  it("sets one on the price step only, sending the exact decimal", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />);
    const price = await screen.findByLabelText("Price (INR)");
    await user.type(price, "3,000.03");
    expect(screen.getByText("Must be a multiple of 0.05.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Set the alert" })).toBeDisabled();
    await user.clear(price);
    await user.type(price, "3,000.05");
    await user.click(screen.getByRole("button", { name: "Set the alert" }));
    expect(await screen.findByText(/Alert set/)).toBeInTheDocument();
    expect(api.state.priceAlerts[0]).toMatchObject({ condition: "ABOVE", price: "3000.05", instrument_id: IDS.instrument });
    expect(api.requests.some((item) => item.method === "POST" && item.path === "/v1/orders")).toBe(false);
  });

  it("offers none where there are no prices", async () => {
    renderScreen(<InstrumentScreen instrumentId={IDS.crypto} />);
    expect(await screen.findByText(/once this instrument has prices/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Set the alert" })).not.toBeInTheDocument();
  });

  it("carries the provider's line beside an alert on restricted prices (V3-14.05)", async () => {
    const api = createFakeApi();
    const line = "Contains figures derived from CoinDCX prices. Not for sharing.";
    api.state.priceAlerts = [{ ...reached, sharing_notice: line }];
    renderScreen(<WatchScreen />, api);
    expect(await within(await screen.findByRole("list", { name: "Price alerts" })).findByText(line)).toBeInTheDocument();
  });

  it("shows a reached alert with the price seen, watches again and deletes", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.priceAlerts = [reached];
    renderScreen(<WatchScreen />, api);
    expect(await screen.findByText("3,000.55")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Watch again/ }));
    expect(await screen.findByText("Watching")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Delete alert/ }));
    expect(await screen.findByText("No price alerts yet")).toBeInTheDocument();
  });
});
