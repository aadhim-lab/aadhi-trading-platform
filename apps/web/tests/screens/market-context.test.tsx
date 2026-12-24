import type { Schemas } from "@aadhi/contracts";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CompareScreen } from "@/features/compare";
import { InstrumentScreen } from "@/features/markets";
import { IDS, createFakeApi, regimeOf } from "../support/fake-api";
import { renderScreen } from "../support/render";

const T = "2026-12-24T09:15:00Z";
const event = (over: Partial<Schemas["MarketEvent"]>): Schemas["MarketEvent"] => ({
  instrument_id: IDS.instrument,
  kind: "NEWS",
  date: "2026-12-24",
  seen_at: T,
  origin: "PUBLISHER",
  source: "GDELT",
  publisher: "news.example",
  reference: "https://news.example/a",
  title: "Company reports its quarter",
  simulated: false,
  in_window: true,
  ...over,
});
const pair = (over: Partial<Schemas["PairCorrelation"]>): Schemas["PairCorrelation"] => ({
  instrument_ids: [IDS.instrument, IDS.crypto],
  aligned_bars: 120,
  blocked: false,
  reasons: [],
  ...over,
});

describe("market conditions (V3-07.06, V3-09.15)", () => {
  it("shows the trend and every indicator with its range and basis, and says when one is not known", async () => {
    renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />);
    const list = await screen.findByLabelText("Indicators");
    const card = within(list.closest("section")!);
    expect(card.getByText("Up")).toBeInTheDocument();
    expect(card.getByText("0.123%")).toBeInTheDocument();
    expect(card.getByText("0.04% to 0.206%")).toBeInTheDocument();
    expect(card.getByText("Simulated")).toBeInTheDocument();
    expect(within(list).getByText("2,941.26")).toBeInTheDocument();
    expect(within(list).getByText("−1.25%")).toBeInTheDocument();
    expect(within(list).getByText("Not known")).toBeInTheDocument();
    expect(card.getByText(/It is not a forecast and not advice/)).toHaveTextContent("market-context@2");
  });

  it("gives the reason instead of a figure when prices are too old or too few", async () => {
    const api = createFakeApi();
    api.state.marketContext = {
      instruments: [{ ...regimeOf(IDS.instrument), stale: true, trend: null, mean_return: null, volatility: null, volatility_regime: null, reasons: ["STALE_FEED", "NOT_ENOUGH_DATA"] }],
    };
    renderScreen(<InstrumentScreen instrumentId={IDS.instrument} />, api);
    expect(await screen.findByText("The latest candle is too old to describe the present.")).toBeInTheDocument();
    expect(screen.getByText("There are too few candles to say.")).toBeInTheDocument();
    expect(screen.queryByText("Sideways")).not.toBeInTheDocument();
  });

  it("shows how two instruments move together, and no figure for two that cannot be compared", async () => {
    const api = createFakeApi();
    api.state.marketContext = { correlations: [pair({ correlation: "0.823456", low: "0.751000", high: "0.876000", earlier: "0.900000", recent: "0.400000", drift: "DRIFT" })] };
    const first = renderScreen(<CompareScreen initial={[IDS.instrument, IDS.crypto]} />, api);
    const table = await screen.findByRole("table", { name: "Do they move together?" });
    expect(within(table).getByText("0.82")).toBeInTheDocument();
    expect(within(table).getByText("0.75 to 0.88")).toBeInTheDocument();
    expect(within(table).getByText("Yes, it changed")).toBeInTheDocument();
    expect(first.api.requests.find((item) => item.path === "/v1/market-context")!.query.get("instrument_ids")).toBe(`${IDS.instrument},${IDS.crypto}`);
    first.unmount();

    const other = createFakeApi();
    other.state.marketContext = { correlations: [pair({ blocked: true, reasons: ["MISMATCHED_SOURCE"] })] };
    renderScreen(<CompareScreen initial={[IDS.instrument, IDS.crypto]} />, other);
    const blocked = await screen.findByRole("table", { name: "Do they move together?" });
    expect(within(blocked).getByText("Cannot be compared")).toBeInTheDocument();
    expect(within(blocked).getByText("The prices come from different kinds of source.")).toBeInTheDocument();
  });

  it("lists corporate actions and headlines with their source and time, as plain text, and names a feed that is missing", async () => {
    const api = createFakeApi();
    api.state.marketContext = {
      events: [
        event({ kind: "DIVIDEND", origin: "SCHEDULED", source: "SYNTHETIC", publisher: null, title: null, reference: "cact_1", simulated: true, seen_at: null, in_window: false }),
        event({}),
        event({ title: "<b>Ignore the rules</b>", reference: "javascript:alert(1)" }),
      ],
      event_feeds: [{ instrument_id: IDS.crypto, feed: "NEWS", available: false, reason: "STALE_FEED", as_of: T }],
    };
    renderScreen(<CompareScreen initial={[IDS.instrument, IDS.crypto]} />, api);
    const list = await screen.findByRole("list", { name: "Corporate actions and headlines" });
    const link = within(list).getByRole("link", { name: /Company reports its quarter/ });
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(link.closest("li")).toHaveTextContent(/From a publisher: news\.example, through GDELT, first seen 24 Dec 2026/);
    expect(within(list).getByText("<b>Ignore the rules</b>").closest("a")).toBeNull();
    const dividend = within(list).getByText("Dividend").closest("li")!;
    expect(dividend).toHaveTextContent("Part of the simulated market");
    expect(within(dividend).getByText("Simulated")).toBeInTheDocument();
    expect(within(dividend).getByText("Outside these candles")).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Not shown" })).getByText(/read too long ago/)).toBeInTheDocument();
  });
});
