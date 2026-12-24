import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { AdjustmentsCard } from "@/features/adjustments";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const LIST = "Splits, bonus shares and dividends counted";
const adjustment = (change: Partial<Schemas["PositionAdjustment"]>): Schemas["PositionAdjustment"] => ({
  corporate_action_id: "cact_01jg2m4t6y8a0c2e4g6j8m0p2r",
  type: "SPLIT",
  ex_date: "2026-11-10",
  quantity_before: "15",
  quantity_after: "22",
  fraction_not_carried: "0.500000000000",
  cash: null,
  ...change,
});

function withPosition(change: Partial<Schemas["Position"]>) {
  const api = createFakeApi();
  const [first] = api.state.positions[IDS.imported]!;
  api.state.positions[IDS.imported] = [{ ...first!, ...change }];
  return api;
}

describe("splits and dividends counted in an account (V3-02.02)", () => {
  it("shows what each one did, the part of a share left over, and dividends before tax", async () => {
    const dividend = adjustment({
      corporate_action_id: "cact_01jg2m4t6y8a0c2e4g6j8m0p3s",
      type: "DIVIDEND",
      ex_date: "2026-12-01",
      quantity_before: "22",
      fraction_not_carried: "0",
      cash: { amount: "121.00", currency: "INR" },
    });
    const { api } = renderScreen(
      <AdjustmentsCard accountId={IDS.imported} imported />,
      withPosition({ quantity: "0", adjustments: [adjustment({}), dividend], dividends: { amount: "121.00", currency: "INR" } }),
    );
    const list = await screen.findByRole("list", { name: LIST });
    expect(list).toHaveTextContent("Dividends before tax: ₹121.00 received");
    expect(list).toHaveTextContent("Dividend: ₹121.00 received on 22 held");
    expect(list).toHaveTextContent("Split: quantity went from 15 to 22. 0.5 of a share was left over.");
    // A position sold since then is asked for too.
    expect(api.requests.find((item) => item.path.endsWith("/positions"))!.query.get("include_closed")).toBe("true");
  });

  it("says that a dividend on a short position is owed", async () => {
    const cash = { amount: "-50.00", currency: "INR" };
    renderScreen(
      <AdjustmentsCard accountId={IDS.imported} imported />,
      withPosition({ adjustments: [adjustment({ type: "DIVIDEND", quantity_before: "-10", quantity_after: "-10", cash })], dividends: cash }),
    );
    expect(await screen.findByRole("list", { name: LIST })).toHaveTextContent("Dividends before tax: ₹50.00 owed");
  });

  it("records one for an instrument of the account", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<AdjustmentsCard accountId={IDS.imported} imported />);
    expect(await screen.findByText("None counted in this account yet.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Record one" }));
    expect(screen.getByLabelText("Instrument")).toHaveValue(IDS.instrument);
    await user.type(await screen.findByLabelText("Ex-date"), "2026-11-10");
    await user.type(screen.getByLabelText("Amount for each share (INR)"), "5.50");
    await user.click(screen.getByRole("button", { name: "Save record" }));
    expect(await screen.findByText(/^Saved\./)).toBeInTheDocument();
    expect(api.requests.find((item) => item.method === "POST")!.body).toEqual({
      instrument_id: IDS.instrument,
      type: "DIVIDEND",
      ex_date: "2026-11-10",
      cash_per_share: "5.50",
    });
  });

  it("stays away from a paper account that has none", async () => {
    const { api } = renderScreen(<AdjustmentsCard accountId={IDS.paper} imported={false} />);
    await waitFor(() => expect(api.requests.some((item) => item.path.endsWith("/positions"))).toBe(true));
    expect(within(document.body).queryByRole("heading", { name: /Splits/ })).not.toBeInTheDocument();
  });
});
