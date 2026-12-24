import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { InstrumentScreen, MarketsScreen } from "@/features/markets";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

describe("markets screen", () => {
  it("lists instruments with exact prices, and says so when one has no price", async () => {
    const { api } = renderScreen(<MarketsScreen />);
    const table = await screen.findByRole("table", { name: "Instruments" });
    const reliance = within(table).getByRole("link", { name: /RELIANCE/ }).closest("tr")!;
    expect(await within(reliance).findByText("2,950.20")).toBeInTheDocument();
    expect(within(reliance).getByText("2,950.10")).toBeInTheDocument();
    expect(within(reliance).getByText("2,950.35")).toBeInTheDocument();
    expect(within(reliance).getByText("Simulated")).toBeInTheDocument();
    const bitcoin = within(table).getByRole("link", { name: /BTCINR/ }).closest("tr")!;
    expect(within(bitcoin).getByText("No price")).toBeInTheDocument();

    const asked = api.requests.find((item) => item.path === "/v1/markets/quotes")!;
    expect(asked.query.getAll("instrument_ids")).toEqual([[IDS.instrument, IDS.crypto].sort().join(",")]);
  });

  it("searches by text and by type on the server", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<MarketsScreen />);
    await screen.findByRole("table", { name: "Instruments" });
    await user.type(screen.getByLabelText("Search"), "btc");
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() => expect(screen.queryByRole("link", { name: /RELIANCE/ })).not.toBeInTheDocument());
    expect(screen.getAllByRole("link", { name: /BTCINR/ }).length).toBeGreaterThan(0);

    await user.selectOptions(screen.getByLabelText("Type"), "EQUITY");
    expect((await screen.findAllByText("No instrument matches")).length).toBeGreaterThan(0);
    const last = api.requests.filter((item) => item.path === "/v1/markets/instruments").at(-1)!;
    expect(last.query.get("q")).toBe("btc");
    expect(last.query.get("asset_class")).toBe("EQUITY");
  });

  it("starts with the simulated market and searches everywhere", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<MarketsScreen />);
    await screen.findByRole("table", { name: "Instruments" });
    const asked = () => api.requests.filter((item) => item.path === "/v1/markets/instruments").at(-1)!.query;
    expect(asked().get("venue")).toBe("SIM");
    await user.click(screen.getByRole("button", { name: "Show every instrument" }));
    await waitFor(() => expect(asked().get("venue")).toBeNull());
    await user.click(await screen.findByRole("button", { name: "Show the simulated market" }));
    await user.type(screen.getByLabelText("Search"), "INFY");
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() => expect(asked().get("q")).toBe("INFY"));
    expect(asked().get("venue")).toBeNull();
  });

  it("keeps the list and says prices are missing when quotes fail", async () => {
    const { api } = renderScreen(<MarketsScreen />, undefined);
    api.failNext("GET", "/v1/markets/quotes", { status: 500, code: "INTERNAL" });
    expect(await screen.findByText("Prices could not be loaded, so none are shown.")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /RELIANCE/ }).length).toBeGreaterThan(0);
  });
});

describe("instrument screen", () => {
  it("shows the latest price, the candle read-out and the trading rules as exact decimals", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />);
    expect(await screen.findByRole("heading", { name: "RELIANCE · NSE" })).toBeInTheDocument();
    expect(screen.getAllByText("Simulated").length).toBeGreaterThan(0);
    expect(await screen.findByText("2,950.20")).toBeInTheDocument();
    // The read-out starts on the newest candle, which fell.
    expect(await screen.findByText("2,933.40")).toBeInTheDocument();
    expect(screen.getByText("▼ down")).toBeInTheDocument();
    expect(screen.getByText("0.05")).toBeInTheDocument();

    await user.click(screen.getByText("1 day"));
    await waitFor(() =>
      expect(api.requests.filter((item) => item.path === "/v1/markets/candles").at(-1)!.query.get("interval")).toBe("1d"),
    );
  });

  it("gives no age to an empty quote, which is what an instrument without a feed has", async () => {
    const api = createFakeApi();
    const [first] = api.state.quotes;
    api.state.quotes = [{ ...first!, instrument_id: IDS.instrument, last: null, bid: null, ask: null, as_of: "1970-01-01T00:00:00Z", stale: true }];
    renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />, api);
    expect(await screen.findByText("No price yet for this instrument")).toBeInTheDocument();
    expect(screen.queryByText(/out of date/i)).not.toBeInTheDocument();
  });

  it("says so when there is no price and no history", async () => {
    renderScreen(<InstrumentScreen instrumentId={IDS.crypto} />);
    expect(await screen.findByText("No price yet for this instrument")).toBeInTheDocument();
    expect(await screen.findByText("No price history for this period")).toBeInTheDocument();
  });
});
