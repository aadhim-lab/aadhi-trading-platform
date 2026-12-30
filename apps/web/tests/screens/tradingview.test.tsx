import type { Schemas } from "@aadhi/contracts";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { SignalSourcesScreen } from "@/features/signal-sources";
import { alertMessage } from "@/features/tradingview";
import { brand } from "@/lib/brand";
import { createFakeApi, IDS, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const T0 = "2026-12-28T09:15:00Z";

function withStrategy(): FakeApi {
  const api = createFakeApi();
  api.state.strategies = [
    {
      strategy_id: "str_1",
      name: "Trend",
      kind: "TREND_FOLLOWING",
      status: "DRAFT",
      created_at: T0,
      versions: [{ strategy_version_id: "stv_1", version: 1, created_at: T0 }],
    } as unknown as Schemas["Strategy"],
  ];
  return api;
}

describe("alerts of TradingView (V3-28.03)", () => {
  it("connects TradingView and shows the address once, with the text for the alert", async () => {
    const user = userEvent.setup();
    const api = withStrategy();
    renderScreen(<SignalSourcesScreen />, api);
    await user.click(await screen.findByRole("button", { name: "Connect TradingView" }));
    const matches = await screen.findByRole("list", { name: "Matching instruments" });
    await user.click((await within(matches).findAllByRole("button", { name: /RELIANCE/ }))[0]!);
    await user.type(screen.getByLabelText("Largest quantity of one alert"), "5");

    // The symbol is never guessed: without it nothing is sent.
    const symbol = await screen.findByLabelText("What TradingView calls RELIANCE");
    await user.click(screen.getByRole("button", { name: "Connect it" }));
    expect(screen.getByText(/for example NSE:RELIANCE/)).toBeInTheDocument();
    const sent = () => api.requests.filter((item) => item.path === "/v1/signal-sources/tradingview");
    expect(sent()).toHaveLength(0);
    await user.type(symbol, "nse:reliance");
    await user.click(screen.getByRole("button", { name: "Connect it" }));

    expect(await screen.findByText(/shown only this once/)).toBeInTheDocument();
    expect(sent()[0]!.body).toEqual({
      name: "TradingView",
      account_id: IDS.paper,
      strategy_version_id: "stv_1",
      instruments: [{ instrument_id: IDS.instrument, tradingview_symbol: "NSE:RELIANCE" }],
      max_quantity: "5",
      max_per_minute: 10,
    });
    const address = `https://api.${brand.domain}/v1/signals/tradingview?token=secret-of-the-source`;
    expect(screen.getByLabelText("Webhook URL")).toHaveValue(address);
    await user.click(screen.getByRole("button", { name: "I have copied the address" }));
    expect(screen.queryByDisplayValue(address)).not.toBeInTheDocument();
    expect(await screen.findByText(/on TradingView NSE:RELIANCE/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change the key" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Revoke" })).toBeInTheDocument();
  });

  it("writes the text that the gateway reads", () => {
    expect(JSON.parse(alertMessage("buy", "2"))).toEqual({ exchange: "{{exchange}}", ticker: "{{ticker}}", side: "buy", quantity: "2", sent_at: "{{timenow}}" });
    expect(JSON.parse(alertMessage("strategy", "2")).side).toBe("{{strategy.order.action}}");
  });
});
