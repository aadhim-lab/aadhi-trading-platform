import type { Schemas } from "@aadhi/contracts";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TradeScreen } from "@/features/trade";
import { brand } from "@/lib/brand";
import { createFakeApi, IDS, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

afterEach(() => vi.useRealTimers());

/** An account with limits, which is what an order needs. */
function ready(): FakeApi {
  const api = createFakeApi();
  const inr = (amount: string) => ({ amount, currency: "INR" });
  api.state.policies[IDS.paper] = {
    policy_id: "rpl_01jg2m4t6y8a0c2e4g6j8m0p2r",
    account_id: IDS.paper,
    version: 1,
    limits: {
      max_order_notional: inr("100000"),
      max_position_notional: inr("300000"),
      max_gross_exposure: inr("900000"),
      max_daily_loss: inr("25000"),
      max_drawdown_pct: "10",
      max_leverage: "1.5",
    },
    effective_from: "2026-12-24T09:15:00Z",
    created_by: IDS.user,
  };
  return api;
}

const sent = (api: FakeApi, path: string) => api.requests.filter((item) => item.method === "POST" && item.path === path);
const orders = (api: FakeApi) => sent(api, "/v1/orders");

async function fill(user: UserEvent, quantity: string, price: string) {
  await user.type(await screen.findByLabelText("Quantity"), quantity);
  await user.type(await screen.findByLabelText("Limit price (INR)"), price);
  await user.click(screen.getByRole("button", { name: "Review order" }));
}

describe("order ticket (V3-13.08)", () => {
  it("previews cost and risk, and sends nothing until the order is confirmed", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<TradeScreen />, ready());
    await user.type(await screen.findByLabelText("Instrument"), "reliance");
    await user.click(await screen.findByRole("button", { name: /RELIANCE/ }));
    await fill(user, "10", "2,450.50");

    const dialog = await screen.findByRole("dialog", { name: "Review your order" });
    expect(within(dialog).getByText("Paper INR")).toBeInTheDocument();
    expect(within(dialog).getByText("₹24,505.00")).toBeInTheDocument();
    expect(within(dialog).getByText("₹8.15")).toBeInTheDocument();
    expect(within(dialog).getByText("Would be accepted")).toBeInTheDocument();
    expect(within(dialog).getByText(brand.simulatedLabel)).toBeInTheDocument();
    expect(orders(api)).toHaveLength(0);

    await user.click(within(dialog).getByRole("button", { name: "Place simulated buy order" }));
    expect(await screen.findByRole("dialog", { name: "Order" })).toBeInTheDocument();
    expect(orders(api)).toHaveLength(1);
    const { body, headers } = orders(api)[0]!;
    expect(body).toEqual({
      account_id: IDS.paper,
      instrument_id: IDS.instrument,
      side: "BUY",
      type: "LIMIT",
      quantity: "10",
      limit_price: "2450.50",
      time_in_force: "DAY",
      client_order_id: headers.get("idempotency-key"),
    });
    // The preview was for exactly the order that was sent.
    expect(sent(api, "/v1/orders/preview")[0]!.body).toEqual(body);
  });

  it("cannot place an order that risk would refuse, and says which limit it breaks", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<TradeScreen instrumentId={IDS.instrument} />, ready());
    await fill(user, "100", "2450.50");
    const dialog = await screen.findByRole("dialog", { name: "Review your order" });
    expect(within(dialog).getByText("Would be refused")).toBeInTheDocument();
    expect(within(dialog).getByText("Size of a single order")).toBeInTheDocument();
    expect(within(dialog).getByText("Limit 1,00,000, this order 2,45,050.00")).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: /Place simulated/ })).not.toBeInTheDocument();
    expect(orders(api)).toHaveLength(0);
  });

  it("sends a sell stop limit order with both prices, exactly as typed", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<TradeScreen instrumentId={IDS.instrument} />, ready());
    await user.click(await screen.findByLabelText("Sell"));
    await user.selectOptions(screen.getByLabelText("Order type"), "STOP_LIMIT");
    await user.selectOptions(screen.getByLabelText("Valid for"), "GTC");
    await user.type(await screen.findByLabelText("Stop price (INR)"), "2440.10");
    await fill(user, "3", "2439.95");
    await user.click(await screen.findByRole("button", { name: "Place simulated sell order" }));
    await waitFor(() => expect(orders(api)).toHaveLength(1));
    expect(orders(api)[0]!.body).toMatchObject({ side: "SELL", type: "STOP_LIMIT", stop_price: "2440.10", limit_price: "2439.95", time_in_force: "GTC" });
  });

  it("sends no price with a market order", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<TradeScreen instrumentId={IDS.instrument} />, ready());
    await user.type(await screen.findByLabelText(/Limit price/), "2450.50");
    await user.selectOptions(screen.getByLabelText("Order type"), "MARKET");
    await user.type(screen.getByLabelText("Quantity"), "3");
    await user.click(screen.getByRole("button", { name: "Review order" }));
    await user.click(await screen.findByRole("button", { name: "Place simulated buy order" }));
    await waitFor(() => expect(orders(api)).toHaveLength(1));
    expect(orders(api)[0]!.body).not.toHaveProperty("limit_price");
  });

  it("refuses a quantity or price that does not fit the instrument's steps", async () => {
    const user = userEvent.setup();
    renderScreen(<TradeScreen instrumentId={IDS.instrument} />, ready());
    await screen.findByText("Lot size 1");
    await user.type(screen.getByLabelText("Quantity"), "1.5");
    await user.type(screen.getByLabelText("Limit price (INR)"), "2450.52");
    expect(screen.getByText("Must be a multiple of 1.")).toBeInTheDocument();
    expect(screen.getByText("Must be a multiple of 0.05 INR.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Review order" })).toBeDisabled();
  });

  it("shows what the order ties up of the account's own money, and what stays free", async () => {
    const user = userEvent.setup();
    renderScreen(<TradeScreen instrumentId={IDS.instrument} />, ready());
    await fill(user, "10", "2450.50");
    const dialog = await screen.findByRole("dialog", { name: "Review your order" });
    expect(within(dialog).getByText("Own money this order ties up").nextElementSibling).toHaveTextContent("₹12,252.50");
    expect(within(dialog).getByText("Own money still free after it").nextElementSibling).toHaveTextContent("₹4,87,747.50");
    expect(within(dialog).getByText(/at most 2 times what the account is worth/)).toBeInTheDocument();
  });

  it("asks for a new check once the estimate is more than 30 seconds old", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const { api } = renderScreen(<TradeScreen instrumentId={IDS.instrument} />, ready());
    await fill(user, "10", "2450.50");
    await screen.findByRole("button", { name: "Place simulated buy order" });
    act(() => void vi.advanceTimersByTime(32_000));
    expect(screen.queryByRole("button", { name: /Place simulated/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Check again" }));
    expect(await screen.findByRole("button", { name: "Place simulated buy order" })).toBeInTheDocument();
    expect(sent(api, "/v1/orders/preview")).toHaveLength(2);
    expect(orders(api)).toHaveLength(0);
  });
});

describe("an order with no answer (V3-13.09)", () => {
  async function loseTheAnswer(api: FakeApi, user: UserEvent, arrived: boolean) {
    const real = api.handle.bind(api);
    let lost = false;
    api.handle = async (request) => {
      if (!lost && request.method === "POST" && new URL(request.url).pathname.endsWith("/v1/orders")) {
        lost = true;
        if (arrived) await real(request);
        throw new TypeError("connection lost");
      }
      return real(request);
    };
    renderScreen(<TradeScreen instrumentId={IDS.instrument} />, api);
    await fill(user, "10", "2450.50");
    await user.click(await screen.findByRole("button", { name: "Place simulated buy order" }));
    expect(await screen.findByText("No answer came back for this order.")).toBeInTheDocument();
    // Nothing can be placed from the form until this one is settled.
    expect(screen.queryByRole("button", { name: "Review order" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Check this order" }));
  }

  it("finds the order when it did arrive, and never sends a second", async () => {
    const user = userEvent.setup();
    const api = ready();
    await loseTheAnswer(api, user, true);
    expect(await screen.findByRole("dialog", { name: "Order" })).toBeInTheDocument();
    expect(orders(api)).toHaveLength(1);
  });

  it("offers to send it again with the same order ID when it never arrived", async () => {
    const user = userEvent.setup();
    const api = ready();
    await loseTheAnswer(api, user, false);
    await user.click(await screen.findByRole("button", { name: "Send it again" }));
    expect(await screen.findByRole("dialog", { name: "Order" })).toBeInTheDocument();
    const id = (sent(api, "/v1/orders/preview")[0]!.body as Schemas["OrderRequest"]).client_order_id;
    expect(orders(api).map((item) => (item.body as Schemas["OrderRequest"]).client_order_id)).toEqual([id]);
  });

  it("gives an order the server refused outright a new ID when it is tried again", async () => {
    const user = userEvent.setup();
    const api = ready();
    api.failNext("POST", "/v1/orders", { status: 422, code: "VALIDATION_FAILED", detail: "Not a valid order." });
    renderScreen(<TradeScreen instrumentId={IDS.instrument} />, api);
    await fill(user, "10", "2450.50");
    await user.click(await screen.findByRole("button", { name: "Place simulated buy order" }));
    expect(await screen.findByText("Not a valid order.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Review order" }));
    await user.click(await screen.findByRole("button", { name: "Place simulated buy order" }));
    await waitFor(() => expect(orders(api)).toHaveLength(2));
    const [first, second] = orders(api).map((item) => (item.body as Schemas["OrderRequest"]).client_order_id);
    expect(first).not.toBe(second);
  });
});

describe("when no order can be placed (V3-04.06)", () => {
  it("says so when no limits are set", async () => {
    renderScreen(<TradeScreen />);
    expect(await screen.findByText("No risk limits are set for this account.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review order" })).not.toBeInTheDocument();
  });

  it("says so while trading is stopped", async () => {
    const api = ready();
    await api.handle(
      new Request("http://web.test/api/v1/risk/halts", {
        method: "POST",
        headers: { "idempotency-key": "web-0123456789abcdef" },
        body: JSON.stringify({ scope: "TENANT", reason: "drill" }),
      }),
    );
    renderScreen(<TradeScreen />, api);
    expect(await screen.findByText(/Trading is stopped, so new orders are refused/)).toBeInTheDocument();
  });

  it("lets a role that cannot trade see orders without the ticket or the actions", async () => {
    const user = userEvent.setup();
    const api = ready();
    api.state.me.membership.roles = ["RISK_OFFICER"];
    renderScreen(<TradeScreen />, api);
    expect(await screen.findByText("Your role can see orders but not place them.")).toBeInTheDocument();
    await user.click((await screen.findAllByRole("button", { name: "Details" }))[0]!);
    const dialog = await screen.findByRole("dialog", { name: "Order" });
    await within(dialog).findByText("Working");
    expect(within(dialog).queryByRole("button", { name: "Cancel order" })).not.toBeInTheDocument();
  });
});

describe("open orders (V3-13.09, V3-13.10)", () => {
  async function openFirst(user: UserEvent) {
    await user.click((await screen.findAllByRole("button", { name: "Details" }))[0]!);
    return screen.findByRole("dialog", { name: "Order" });
  }

  it("asks before cancelling and does not call it cancelled until the venue confirms", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<TradeScreen />, ready());
    const orderId = api.state.orders[0]!.order_id;
    const dialog = await openFirst(user);
    await user.click(await within(dialog).findByRole("button", { name: "Cancel order" }));
    expect(sent(api, `/v1/orders/${orderId}/cancel`)).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "Cancel this order" }));
    expect(await within(dialog).findByText("Cancel pending")).toBeInTheDocument();
    expect(within(dialog).queryByText("Cancelled")).not.toBeInTheDocument();
    expect(sent(api, `/v1/orders/${orderId}/cancel`)).toHaveLength(1);
  });

  it("sends only what changed and then follows the new order", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<TradeScreen />, ready());
    const orderId = api.state.orders[0]!.order_id;
    const dialog = await openFirst(user);
    await user.click(await within(dialog).findByRole("button", { name: "Change" }));
    expect(within(dialog).getByRole("button", { name: "Change order" })).toBeDisabled();
    fireEvent.change(within(dialog).getByLabelText("Limit price"), { target: { value: "2460.00" } });
    await user.click(within(dialog).getByRole("button", { name: "Change order" }));
    await waitFor(() => expect(api.state.orders[0]!.order_id).not.toBe(orderId));
    expect(sent(api, `/v1/orders/${orderId}/replace`)[0]!.body).toEqual({ limit_price: "2460.00" });
    expect(await screen.findByText(api.state.orders[0]!.order_id)).toBeInTheDocument();
  });

  it("explains an order whose outcome is unknown", async () => {
    const user = userEvent.setup();
    renderScreen(<TradeScreen />, ready());
    await screen.findAllByRole("button", { name: "Details" });
    await user.selectOptions(screen.getByLabelText("Show"), "UNKNOWN");
    await waitFor(() => expect(screen.getAllByRole("button", { name: "Details" })).toHaveLength(2)); // table and phone list
    const dialog = await openFirst(user);
    expect(await within(dialog).findByText(/never sent a second time/)).toBeInTheDocument();
  });
});
