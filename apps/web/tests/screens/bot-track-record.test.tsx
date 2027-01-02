import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { BotTrackRecordCard } from "@/features/bot-track-record";
import { createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const T0 = "2026-12-24T09:15:00Z";
const inr = (amount: string): Schemas["Money"] => ({ amount, currency: "INR" });
const bot = (n: number, more: Partial<Schemas["BotTrack"]>): Schemas["BotTrack"] => ({
  bot_id: `bot_${n}`, name: `Bot ${n}`, account_id: "acct_1", kind: "TREND_FOLLOWING", state: "RUNNING", started_at: T0, as_of: T0,
  capital: inr("10000"), fees_paid: inr("12"), trades: 120, days_measured: 40, real_prices: true, verdict: "NO_GAIN",
  reason: "After costs it did no better than cash.", simulated: true, ...more,
});
const record: Schemas["BotTrackRecord"] = {
  available: true,
  items: [
    bot(1, { result: inr("250"), result_pct: "2.5", holding_result: inr("400"), holding_result_pct: "4", against_holding: inr("-150"), worst_fall_pct: "3.1", verdict: "BEHIND_HOLDING", reason: "Holding did better." }),
    bot(2, { state: "STOPPED", ended_at: T0, result: inr("-900"), result_pct: "-9", holding_result: inr("-1000"), holding_result_pct: "-10", against_holding: inr("100"), worst_fall_pct: "11" }),
    bot(3, { as_of: null, real_prices: null, verdict: "NOT_KNOWN", reason: "It has not been measured yet." }),
  ],
  never_started: 2,
  pass_mark: { version: "bot-pass-mark@1", min_days: 30, min_trades: 100, bots_compared: 3, text: "A bot passes after 30 measured days." },
  statement: "All trading is simulated.",
  sharing_notice: "Contains figures derived from CoinDCX prices. Not for sharing.",
  simulated: true,
};

describe("the track record of the bots (V3-08.09)", () => {
  it("shows losing and stopped bots next to holding, and what has to be reached", async () => {
    const api = createFakeApi();
    api.state.botTrackRecord = record;
    renderScreen(<BotTrackRecordCard accountId="acct_1" />, api);
    expect(await screen.findByRole("heading", { name: "Track record" })).toBeInTheDocument();
    expect(screen.getByText(/1 of 2 bots are ahead of cash, 1 ahead of just holding/)).toBeInTheDocument();
    for (const text of ["Behind holding", "No gain", "Not known", /^[-\u2212]9%$/, /^[-\u2212]10%$/]) expect(screen.getAllByText(text).length).toBeGreaterThan(0);
    expect(screen.getByText(/Never started, so not listed: 2/)).toBeInTheDocument();
    expect(screen.getByText(/after 30 measured days/)).toBeInTheDocument();
    expect(screen.getByText(/Not for sharing/)).toBeInTheDocument();
    expect(screen.getByText("Only you see this")).toBeInTheDocument();
  });

  it("shows nothing to a workspace that may not see it", async () => {
    const { api } = renderScreen(<BotTrackRecordCard accountId="acct_1" />);
    await waitFor(() => expect(api.requests.some((request) => request.path === "/v1/bot-track-record")).toBe(true));
    expect(screen.queryByRole("heading")).not.toBeInTheDocument();
  });
});
