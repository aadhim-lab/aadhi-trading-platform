import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { RebalanceScreen } from "@/features/rebalance";
import { IDS, createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const money = (amount: string) => ({ amount, currency: "INR" });
const CLIENT_ID = "rebalance-0123456789abcdef01234567";

/** An account that may trade: no stop, and limits are set. */
function trading(): FakeApi {
  const fake = createFakeApi();
  fake.state.halts = [];
  fake.state.policies[IDS.paper] = {
    policy_id: "rpl_01jg2m4t6y8a0c2e4g6j8m0p2r",
    account_id: IDS.paper,
    version: 1,
    limits: {
      max_order_notional: money("100000"),
      max_position_notional: money("300000"),
      max_gross_exposure: money("900000"),
      max_daily_loss: money("25000"),
      max_drawdown_pct: "10",
      max_leverage: "1.5",
    },
    effective_from: "2026-12-24T09:15:00Z",
    created_by: IDS.user,
  };
  return fake;
}

function api(): FakeApi {
  const fake = trading();
  const [mandate] = fake.state.mandates;
  fake.state.mandates = [{ ...mandate!, status: "APPROVED", terms: { ...mandate!.terms, instrument_ids: [IDS.instrument, IDS.crypto], expires_at: "2099-01-31T10:00:00Z" } }];
  fake.state.orders = [];
  const line = { target_weight_pct: "30", target_value: money("15000"), current_quantity: "0", reason_codes: [] as Schemas["ReasonCode"][] };
  fake.state.rebalance = [
    {
      ...line,
      instrument_id: IDS.instrument,
      action: "BUY",
      quantity: "5",
      current_value: money("0"),
      estimated_notional: money("14750.00"),
      order: { account_id: IDS.paper, instrument_id: IDS.instrument, side: "BUY", type: "MARKET", quantity: "5", time_in_force: "DAY", client_order_id: CLIENT_ID },
    },
    { ...line, instrument_id: IDS.crypto, action: "BLOCKED", quantity: "0", current_value: null, reason_codes: ["STALE_DATA"], note: "There is no current price for this instrument." },
  ];
  return fake;
}
const posts = (fake: FakeApi, path: string) => fake.requests.filter((item) => item.method === "POST" && item.path === path);

async function fill(user: ReturnType<typeof userEvent.setup>, first: string, second: string) {
  const [one, two] = await waitFor(() => {
    const fields = within(screen.getByRole("group", { name: /Share of that money/ })).getAllByRole("textbox");
    expect(fields).toHaveLength(2);
    return fields;
  });
  await user.clear(one!);
  await user.type(one!, first);
  await user.clear(two!);
  if (second) await user.type(two!, second);
}

describe("rebalancing (V3-09.07, V3-09.19)", () => {
  it("asks with exact shares, shows what is not possible, and orders only after a person confirms", async () => {
    const user = userEvent.setup();
    const fake = api();
    renderScreen(<RebalanceScreen />, fake);
    await screen.findByRole("group", { name: /Share of that money/ });
    await fill(user, "30.10", "29.9");
    expect(screen.getByText("60%")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show the orders" }));
    const table = await screen.findByRole("table", { name: "Proposed orders" });
    expect(posts(fake, "/v1/rebalances/proposal")[0]!.body).toMatchObject({
      account_id: IDS.paper,
      targets: [
        { instrument_id: IDS.instrument, weight_pct: "30.10" },
        { instrument_id: IDS.crypto, weight_pct: "29.9" },
      ],
    });
    expect(within(table).getByText("Not possible now")).toBeInTheDocument();
    expect(within(table).getAllByRole("button", { name: "Review order" })).toHaveLength(1);
    expect(posts(fake, "/v1/orders")).toHaveLength(0);
    await user.click(within(table).getByRole("button", { name: "Review order" }));
    await user.click(await screen.findByRole("button", { name: "Place simulated buy order" }));
    expect(await within(table).findByRole("link", { name: "Sent. See the order" })).toBeInTheDocument();
    const [sent] = posts(fake, "/v1/orders");
    expect(sent!.body).toMatchObject({ client_order_id: CLIENT_ID, quantity: "5", side: "BUY" });
    // The next proposal would not count this order.
    expect(await screen.findByText(/1 order is not finished yet/)).toBeInTheDocument();
  });

  it("carries the provider's line when a price it used is restricted (V3-14.05)", async () => {
    const user = userEvent.setup();
    const fake = api();
    fake.state.sharingNotice = "Contains figures derived from CoinDCX prices. Not for sharing.";
    renderScreen(<RebalanceScreen />, fake);
    await screen.findByRole("group", { name: /Share of that money/ });
    await fill(user, "30", "30");
    await user.click(screen.getByRole("button", { name: "Show the orders" }));
    expect(await screen.findByText(fake.state.sharingNotice)).toBeInTheDocument();
  });

  it("does not ask for more than 100 percent, and leaves an empty instrument out", async () => {
    const user = userEvent.setup();
    const fake = api();
    renderScreen(<RebalanceScreen />, fake);
    await screen.findByRole("group", { name: /Share of that money/ });
    await fill(user, "70", "30.01");
    expect(screen.getByText(/more than 100%/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show the orders" })).toBeDisabled();
    await fill(user, "0", "");
    await user.click(screen.getByRole("button", { name: "Show the orders" }));
    await screen.findByRole("table", { name: "Proposed orders" });
    expect(posts(fake, "/v1/rebalances/proposal")[0]!.body).toMatchObject({ targets: [{ instrument_id: IDS.instrument, weight_pct: "0" }] });
  });

  it("looks a lost order up and does not place it a second time", async () => {
    const user = userEvent.setup();
    const fake = api();
    fake.failNext("POST", "/v1/orders", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<RebalanceScreen />, fake);
    await screen.findByRole("group", { name: /Share of that money/ });
    await fill(user, "30", "");
    await user.click(screen.getByRole("button", { name: "Show the orders" }));
    const table = await screen.findByRole("table", { name: "Proposed orders" });
    await user.click(within(table).getByRole("button", { name: "Review order" }));
    await user.click(await screen.findByRole("button", { name: "Place simulated buy order" }));
    expect(await screen.findByText("No answer came back for this order.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show the orders" })).not.toBeInTheDocument();
    expect(posts(fake, "/v1/orders")).toHaveLength(1);
  });

  it("needs an approved permission", async () => {
    const fake = trading();
    renderScreen(<RebalanceScreen />, fake);
    expect(await screen.findByText("No approved permission for this account")).toBeInTheDocument();
  });
});
