import type { Schemas } from "@aadhi/contracts";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CheckupScreen } from "@/features/checkup";
import { formatHeld } from "@/lib/format";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const results: Schemas["CheckupResults"] = {
  currency: "INR",
  basis: "AFTER_CHARGES",
  trades: 30,
  gains: 18,
  losses: 12,
  result_before_charges: "1500.00",
  charges: "620.40",
  result: "879.60",
  turned_by_charges: 3,
  average_gain: "210.00",
  average_loss: "-241.70",
  largest_gain: "900.00",
  largest_loss: "-1200.00",
  median_seconds_held_gains: 5400,
  median_seconds_held_losses: 950400,
  holding: [
    { group: "SAME_DAY", trades: 20, gains: 14, result: "1400.00" },
    { group: "UP_TO_7_DAYS", trades: 0, gains: 0, result: "0.00" },
    { group: "UP_TO_30_DAYS", trades: 10, gains: 4, result: "-520.40" },
    { group: "OVER_30_DAYS", trades: 0, gains: 0, result: "0.00" },
  ],
  opened_soon_after_loss: { group: "OPENED_SOON_AFTER_LOSS", trades: 7, gains: 2, result: "-640.00" },
  instruments: [{ instrument_id: IDS.instrument, trades: 30, gains: 18, result: "879.60" }],
  instruments_traded: 1,
  comparisons: [
    { habit: "QUICK_REENTRY", unit: "SHARE", after_loss: { cases: 12, value: "0.5833" }, after_gain: { cases: 18, value: "0.2222" } },
    { habit: "POSITION_SIZE", unit: "AMOUNT", after_loss: { cases: 12, value: "15000.00" }, after_gain: { cases: 17, value: "9000.00" } },
    { habit: "ORDERS_NEXT_DAY", unit: "ORDERS", after_loss: { cases: 6, value: null }, after_gain: { cases: 14, value: null } },
  ],
};

function show(checkup: Partial<Schemas["TradeCheckup"]>, kind: "imported" | "paper" = "imported") {
  const api = createFakeApi();
  api.state.accounts = api.state.accounts.filter((account) => (account.account_id === IDS.imported) === (kind === "imported"));
  api.state.checkup = checkup;
  return renderScreen(<CheckupScreen />, api);
}

const full = { orders: 64, results: [results], first_trade_at: "2025-04-01T04:00:00Z", last_trade_at: "2026-11-03T09:00:00Z" };

describe("trade check-up (V3-29.06)", () => {
  it("shows the result after charges with what it was before them", async () => {
    show(full);
    expect(await screen.findByText("After estimated charges")).toBeInTheDocument();
    expect(screen.getAllByText("+₹879.60").length).toBeGreaterThan(0);
    expect(screen.getByText("+₹1,500.00")).toBeInTheDocument();
    expect(screen.getByText("₹620.40")).toBeInTheDocument();
    expect(screen.getByText("3 trades gained before charges and did not after them.")).toBeInTheDocument();
    expect(screen.getByText(/64 orders, 01 Apr 2025 to 03 Nov 2026/)).toBeInTheDocument();
    expect(screen.getByText("It is not advice.")).toBeInTheDocument();
  });

  it("puts gains beside losses, and what followed a loss beside what followed a gain", async () => {
    show(full);
    const sizes = await screen.findByRole("table", { name: "Gains and losses side by side" });
    expect(within(sizes).getByRole("row", { name: /Typical time held 1 h 30 min 11 days/ })).toBeInTheDocument();
    const habits = screen.getByRole("table", { name: "After a loss and after a gain" });
    expect(within(habits).getByRole("row", { name: /within an hour 58\.33% ?12 cases 22\.22% ?18 cases/ })).toBeInTheDocument();
    expect(within(habits).getByRole("row", { name: /next day.* Too few ?6 cases Too few ?14 cases/ })).toBeInTheDocument();
    expect(screen.getByText(/7 trades opened within an hour after a loss: 2 gained/)).toBeInTheDocument();
  });

  it("never shows an unknown charge as zero", async () => {
    show({ ...full, results: [{ ...results, basis: "BEFORE_CHARGES", charges: null, turned_by_charges: null, result: "1500.00" }] });
    expect(await screen.findAllByText("Before charges")).toHaveLength(2);
    expect(screen.getByText("Not known")).toBeInTheDocument();
    expect(screen.getByText(/so none are taken off/)).toBeInTheDocument();
  });

  it("says what is not counted", async () => {
    show({ ...full, left_out: { sales_without_purchase: 2, open_positions: 1, ended_contracts: 1, orders_without_time: 0 } });
    expect(await screen.findByText(/2 orders sold shares that were not bought in the file/)).toBeInTheDocument();
    expect(screen.getByText(/some losses may be missing/)).toBeInTheDocument();
    expect(screen.getByText("1 position is still held and not counted.")).toBeInTheDocument();
    expect(screen.queryByText(/a date but no time/)).not.toBeInTheDocument();
  });

  it("asks for a shorter period once", async () => {
    const { api } = show(full);
    await screen.findByText("After estimated charges");
    await userEvent.selectOptions(screen.getByLabelText("Period"), "The last 90 days");
    await screen.findByText("After estimated charges");
    expect(api.state.checkupAsked).toHaveLength(2);
    expect(api.state.checkupAsked[0]).toBe("");
    expect(new Date(api.state.checkupAsked[1]!).getTime()).toBeLessThan(Date.now() - 89 * 86_400_000);
  });

  it("leads to the import when there is nothing to describe", async () => {
    show({});
    expect(await screen.findByRole("link", { name: "Import trades" })).toHaveAttribute("href", "/import");
  });

  it("is about imported accounts", async () => {
    show(full, "paper");
    expect(await screen.findByText("This looks at trades you imported")).toBeInTheDocument();
    expect(screen.queryByText("After estimated charges")).not.toBeInTheDocument();
  });

  it("names a time held in words", () => {
    expect([null, 20, 2700, 7200, 11100, 86400, 1036800].map(formatHeld)).toEqual(["Not known", "under 1 min", "45 min", "2 h", "3 h 5 min", "1 day", "12 days"]);
  });
});
