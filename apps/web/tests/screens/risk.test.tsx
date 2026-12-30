import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { EmergencyStopButton } from "@/features/emergency-stop";
import { LossLimitsCard } from "@/features/loss-limits";
import { RiskScreen } from "@/features/risk";
import { FailedChecks } from "@/features/risk-checks";
import { createFakeApi, IDS } from "../support/fake-api";
import { renderScreen } from "../support/render";

const halts = (api: ReturnType<typeof createFakeApi>) =>
  api.requests.filter((item) => item.method === "POST" && item.path === "/v1/risk/halts");

describe("emergency stop (V3-04.06, V3-13.11)", () => {
  it("stops the whole workspace after an explicit reason and confirmation", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<EmergencyStopButton />);
    await user.click(screen.getByRole("button", { name: "Emergency stop" }));
    const confirm = screen.getByRole("button", { name: "Stop trading now" });
    expect(confirm).toBeDisabled();
    await user.type(screen.getByLabelText("Reason"), "Prices look wrong");
    await user.click(confirm);

    expect(await screen.findByText(/Stopped\. No new orders will be accepted/)).toBeInTheDocument();
    expect(halts(api)).toHaveLength(1);
    expect(halts(api)[0]!.body).toEqual({ scope: "TENANT", reason: "Prices look wrong", cancel_open_orders: true });
    expect(halts(api)[0]!.headers.get("idempotency-key")).toMatch(/^web-[0-9a-f-]{36}$/);
    expect(api.state.halts[0]!.status).toBe("ACTIVE");
    // The stand-in has an order whose outcome is unknown: the screen must not claim all is closed.
    expect(screen.getByText(/Stopping does not close positions/)).toBeInTheDocument();
  });

  it("can stop only the account on show", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<EmergencyStopButton />);
    await user.click(screen.getByRole("button", { name: "Emergency stop" }));
    await user.selectOptions(await screen.findByLabelText("What to stop"), await screen.findByRole("option", { name: /Only the account/ }));
    await user.type(screen.getByLabelText("Reason"), "Check this account");
    await user.click(screen.getByLabelText("Cancel open orders"));
    await user.click(screen.getByRole("button", { name: "Stop trading now" }));
    await waitFor(() => expect(halts(api)).toHaveLength(1));
    expect(halts(api)[0]!.body).toEqual({
      scope: "ACCOUNT",
      scope_id: IDS.paper,
      reason: "Check this account",
      cancel_open_orders: false,
    });
  });

  it("repeats a failed stop with the same idempotency key, so it can never act twice", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.failNext("POST", "/v1/risk/halts", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<EmergencyStopButton />, api);
    await user.click(screen.getByRole("button", { name: "Emergency stop" }));
    await user.type(screen.getByLabelText("Reason"), "Stop");
    await user.click(screen.getByRole("button", { name: "Stop trading now" }));
    expect(await screen.findByText("This part of the platform is not responding.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Stop trading now" }));
    await screen.findByText(/Stopped\. No new orders/);
    const [first, second] = halts(api);
    expect(first!.headers.get("idempotency-key")).toBe(second!.headers.get("idempotency-key"));
    expect(api.state.halts).toHaveLength(1);
  });
});

describe("risk screen (V3-03.05)", () => {
  it("resumes only with a recorded note and confirmed reconciliation, never by itself", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    await api.handle(
      new Request("http://web.test/api/v1/risk/halts", {
        method: "POST",
        headers: { "idempotency-key": "web-0123456789abcdef" },
        body: JSON.stringify({ scope: "TENANT", reason: "drill" }),
      }),
    );
    renderScreen(<RiskScreen />, api);
    await user.click((await screen.findAllByRole("button", { name: "Resume" }))[0]!);
    const resume = screen.getByRole("button", { name: "Resume trading" });
    expect(screen.getByText(/still open or unknown/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Approval note"), "Orders reconciled with the venue");
    expect(resume).toBeDisabled();
    await user.click(screen.getByLabelText(/orders and positions are reconciled/));
    await user.click(resume);
    await waitFor(() => expect(api.state.halts[0]!.status).toBe("RESUMED"));
    const sent = api.requests.find((item) => item.path.endsWith("/resume"))!;
    expect(sent.body).toEqual({ approval_note: "Orders reconciled with the venue", reconciliation_confirmed: true });
    expect(sent.headers.get("idempotency-key")).toBeTruthy();
  });

  it("lists rejected and approved risk decisions with their reasons", async () => {
    renderScreen(<RiskScreen />);
    expect((await screen.findAllByText("Rejected")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("Size of a single order").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Approved").length).toBeGreaterThan(0);
  });
});

describe("who may stop and resume", () => {
  it("offers a trader without authority over the workspace the stop that will work", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.me.membership.roles = ["RETAIL_TRADER"];
    renderScreen(<EmergencyStopButton />, api);
    await user.click(screen.getByRole("button", { name: "Emergency stop" }));
    await screen.findByRole("option", { name: /Only the account/ });
    await waitFor(() => expect(screen.queryByRole("option", { name: "Everything in this workspace" })).not.toBeInTheDocument());
    await user.type(screen.getByLabelText("Reason"), "Stop");
    await user.click(screen.getByRole("button", { name: "Stop trading now" }));
    await screen.findByText(/Stopped\. No new orders/);
    expect(halts(api)[0]!.body).toMatchObject({ scope: "ACCOUNT", scope_id: IDS.paper });
  });

  it("says who must resume when this person may not", async () => {
    const api = createFakeApi();
    api.state.me.membership.roles = ["RETAIL_TRADER"];
    await api.handle(
      new Request("http://web.test/api/v1/risk/halts", {
        method: "POST",
        headers: { "idempotency-key": "web-0123456789abcdef" },
        body: JSON.stringify({ scope: "TENANT", reason: "drill" }),
      }),
    );
    renderScreen(<RiskScreen />, api);
    expect((await screen.findAllByText("An administrator or risk officer must resume")).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Resume" })).not.toBeInTheDocument();
  });
});

describe("risk limits", () => {
  const amounts: ReadonlyArray<[RegExp, string]> = [
    [/Largest single order/, "1,00,000.50"],
    [/Largest position in one instrument/, "300000"],
    [/Largest total exposure/, "900000"],
    [/Largest loss in one day/, "25000"],
    [/Largest fall from the peak/, "10"],
    [/Largest leverage/, "1.5"],
  ];

  it("says orders are refused without limits, then sets them as exact decimals against version 0", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<RiskScreen />);
    expect(await screen.findByText("No limits are set.")).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Set limits" }));
    const dialog = screen.getByRole("dialog", { name: /^Limits for/ });
    expect(within(dialog).getByRole("button", { name: "Save limits" })).toBeDisabled();
    for (const [label, value] of amounts) await user.type(within(dialog).getByLabelText(label), value);
    await user.type(within(dialog).getByLabelText("Orders per minute"), "20");
    await user.type(within(dialog).getByLabelText(/^Losing trades in a row/), "3");
    await user.click(within(dialog).getByRole("button", { name: "Save limits" }));

    expect(await screen.findByText("₹1,00,000.50")).toBeInTheDocument();
    const sent = api.requests.find((item) => item.method === "PUT")!;
    expect(sent.headers.get("if-match")).toBe('"0"');
    expect(sent.body).toEqual({
      max_order_notional: { amount: "100000.50", currency: "INR" },
      max_position_notional: { amount: "300000", currency: "INR" },
      max_gross_exposure: { amount: "900000", currency: "INR" },
      max_daily_loss: { amount: "25000", currency: "INR" },
      max_drawdown_pct: "10",
      max_leverage: "1.5",
      max_orders_per_minute: 20,
      max_losing_streak: 3,
    });
    expect(screen.getAllByText("Platform default")).toHaveLength(4);
    // Answered beside the other limits, and kept when somebody changes one of those.
    await user.click(screen.getByRole("button", { name: "Change limits" }));
    expect(within(screen.getByRole("dialog", { name: /^Limits for/ })).getByLabelText(/^Losing trades in a row/)).toHaveValue("3");
  });

  it("does not overwrite limits that someone else changed while the form was open", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<RiskScreen />);
    await user.click(await screen.findByRole("button", { name: "Set limits" }));
    const dialog = screen.getByRole("dialog", { name: /^Limits for/ });
    for (const [label, value] of amounts) await user.type(within(dialog).getByLabelText(label), value);
    const money = (amount: string) => ({ amount, currency: "INR" });
    api.state.policies[IDS.paper] = {
      policy_id: "rpl_1", account_id: IDS.paper, version: 1, effective_from: "2026-12-24T09:15:00Z", created_by: IDS.user,
      limits: {
        max_order_notional: money("1"), max_position_notional: money("1"), max_gross_exposure: money("1"),
        max_daily_loss: money("1"), max_drawdown_pct: "1", max_leverage: "1",
      },
    };
    await user.click(within(dialog).getByRole("button", { name: "Save limits" }));
    expect(await within(dialog).findByText(/Someone else changed this first/)).toBeInTheDocument();
    expect(api.state.policies[IDS.paper]!.limits.max_order_notional.amount).toBe("1");
  });

  it("names the refused limit as the form does", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.failNext("PUT", `/v1/risk/policies/${IDS.paper}`, {
      status: 422,
      code: "VALIDATION_FAILED",
      errors: [{ field: "max_order_notional", message: "An order cannot be larger than the position limit." }],
    });
    renderScreen(<RiskScreen />, api);
    await user.click(await screen.findByRole("button", { name: "Set limits" }));
    const dialog = screen.getByRole("dialog", { name: /^Limits for/ });
    for (const [label, value] of amounts) await user.type(within(dialog).getByLabelText(label), value);
    await user.click(within(dialog).getByRole("button", { name: "Save limits" }));
    expect(
      await within(dialog).findByText("Largest single order: An order cannot be larger than the position limit."),
    ).toBeInTheDocument();
  });

  it("says until when an account is paused after losing trades in a row (V3-11.07)", async () => {
    const api = createFakeApi();
    api.state.riskStatus = { state: "REACHED" };
    api.state.riskPauses = { losing_streak: 5, paused_until: "2026-12-26T09:15:00Z" };
    renderScreen(<LossLimitsCard accountId={IDS.paper} />, api);
    expect(await screen.findByText(/Paused after 5 losing trades in a row\. New positions are refused until 26 Dec 2026/)).toBeInTheDocument();
    expect(screen.getByText("Limit reached")).toBeInTheDocument();
  });

  it("shows limits but no way to change them to a trader", async () => {
    const api = createFakeApi();
    api.state.me.membership.roles = ["RETAIL_TRADER"];
    renderScreen(<RiskScreen />, api);
    expect(await screen.findByText("No limits are set.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Set limits" })).not.toBeInTheDocument();
  });
});

describe("shares of the total exposure (V3-11.04)", () => {
  const T0 = "2026-12-24T09:15:00Z";
  const inr = (amount: string) => ({ amount, currency: "INR" });

  function withPolicy(budgets?: Schemas["RiskBudgets"]) {
    const api = createFakeApi();
    api.state.policies[IDS.paper] = {
      policy_id: "rpl_1", account_id: IDS.paper, version: 1, effective_from: T0, created_by: IDS.user,
      limits: {
        max_order_notional: inr("100000"), max_position_notional: inr("300000"), max_gross_exposure: inr("900000"),
        max_daily_loss: inr("25000"), max_drawdown_pct: "10", max_leverage: "1.5",
      },
      ...(budgets ? { budgets } : {}),
    };
    const version = (number: number, status: "APPROVED" | "REJECTED"): Schemas["StrategyVersion"] => ({
      strategy_version_id: `stv_${number}`, strategy_id: "stg_1", version: number, spec: {}, spec_hash: "b".repeat(64), sdk_version: "1", created_by: IDS.user, created_at: T0,
      review: { status, spec_hash: "b".repeat(64), decided_by: IDS.user, decided_at: T0, independent: false },
    });
    api.state.strategies = [
      { strategy_id: "stg_1", tenant_id: IDS.tenant, name: "Trend one", kind: "TREND_FOLLOWING", status: "DRAFT", created_by: IDS.user, created_at: T0, versions: [version(1, "APPROVED"), version(2, "REJECTED")] },
    ];
    return api;
  }
  const open = async (user: ReturnType<typeof userEvent.setup>) => {
    await user.click(await screen.findByRole("button", { name: "Change limits" }));
    return within(screen.getByRole("dialog", { name: /^Limits for/ }));
  };
  const lastSent = (api: ReturnType<typeof createFakeApi>) => api.requests.filter((item) => item.method === "PUT").at(-1)!.body as Schemas["RiskLimits"];

  it("sets a share for each part and for one approved strategy, exactly as typed", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<RiskScreen />, withPolicy());
    expect(await screen.findByText(/None set\. One market place, kind of market, currency or strategy may take the whole/)).toBeInTheDocument();
    const dialog = await open(user);
    await user.type(dialog.getByLabelText("Any one kind of market (%)"), "33.30");
    await user.type(dialog.getByLabelText("Positions that move together (%)"), "25");
    const choose = dialog.getByLabelText("Give one strategy its own share");
    await within(choose).findByRole("option", { name: "Trend one, version 1" });
    expect(within(choose).queryByRole("option", { name: /version 2/ })).not.toBeInTheDocument();
    await user.selectOptions(choose, "stv_1");
    await user.click(dialog.getByRole("button", { name: "Add this strategy" }));
    // A strategy that was added needs its share before anything can be saved.
    expect(dialog.getByRole("button", { name: "Save limits" })).toBeDisabled();
    await user.type(dialog.getByLabelText("Trend one, version 1 (%)"), "12.5");
    await user.click(dialog.getByRole("button", { name: "Save limits" }));

    const shares = within(await screen.findByRole("region", { name: "Shares of the total exposure" }));
    expect(await shares.findByText("33.3%")).toBeInTheDocument();
    expect(shares.getByText("Trend one, version 1")).toBeInTheDocument();
    expect(shares.getByText("12.5%")).toBeInTheDocument();
    expect(lastSent(api).budgets).toEqual({
      max_asset_class_exposure_pct: "33.30",
      max_correlated_exposure_pct: "25",
      strategy_budgets: [{ strategy_version_id: "stv_1", max_exposure_pct: "12.5" }],
    });
  });

  it("leaves the shares out when only another limit changed, so the service keeps them", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<RiskScreen />, withPolicy({ max_venue_exposure_pct: "40" }));
    const dialog = await open(user);
    await user.clear(dialog.getByLabelText(/Largest leverage/));
    await user.type(dialog.getByLabelText(/Largest leverage/), "1");
    await user.click(dialog.getByRole("button", { name: "Save limits" }));
    await screen.findByText(/^Version 2/);
    expect(lastSent(api)).not.toHaveProperty("budgets");
    expect(screen.getByText("40%")).toBeInTheDocument();
  });

  it("keeps a share of a venue that is named when another one changes", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<RiskScreen />, withPolicy({ venue_budgets: [{ venue: "SIM", max_exposure_pct: "60" }] }));
    expect(await screen.findByText("Market place SIM")).toBeInTheDocument();
    const dialog = await open(user);
    await user.type(dialog.getByLabelText("Any one market place (%)"), "20");
    await user.click(dialog.getByRole("button", { name: "Save limits" }));
    await screen.findByText(/^Version 2/);
    expect(lastSent(api).budgets).toEqual({ max_venue_exposure_pct: "20", venue_budgets: [{ venue: "SIM", max_exposure_pct: "60" }] });
  });

  it("clears them with an empty answer when the last one is removed", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<RiskScreen />, withPolicy({ max_currency_exposure_pct: "50", venue_budgets: [{ venue: "SIM", max_exposure_pct: "60" }] }));
    const dialog = await open(user);
    await user.clear(dialog.getByLabelText("Any one currency (%)"));
    await user.click(dialog.getByRole("button", { name: "Remove the share for Market place SIM" }));
    await user.click(dialog.getByRole("button", { name: "Save limits" }));
    expect(await screen.findByText(/None set\./)).toBeInTheDocument();
    expect(lastSent(api).budgets).toEqual({});
  });

  it.each(["0", "100.01", "1,5", "-5"])("refuses a share of %s", async (typed) => {
    const user = userEvent.setup();
    renderScreen(<RiskScreen />, withPolicy());
    const dialog = await open(user);
    await user.type(dialog.getByLabelText("Any one market place (%)"), typed);
    expect(dialog.getByText("Enter a number above zero, up to 100.")).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Save limits" })).toBeDisabled();
  });

  it("says in words which share an order went over", () => {
    renderScreen(
      <FailedChecks
        checks={[
          { check: "venue_budget", passed: false, limit: "225000", observed: "SIM 300000.50" },
          { check: "asset_class_budget", passed: false, limit: "225000", observed: "CRYPTO_SPOT 300000" },
          { check: "currency_budget", passed: false, limit: "225000", observed: "UNKNOWN 300000" },
          { check: "strategy_budget", passed: false, limit: "90000", observed: "100000" },
          { check: "correlated_budget", passed: false, limit: "90000", observed: "120000" },
        ]}
      />,
    );
    const said = screen.getAllByRole("listitem").map((item) => item.textContent);
    const part = "This part of the account is as large as your limits allow. Order less, or first sell something in the same part.";
    const together = "You hold much that rises and falls together with this. Order less, or choose something that moves differently.";
    expect(said).toEqual([
      `Share at one market placeLimit 2,25,000, with this order 3,00,000.50 (SIM)${part}`,
      `Share in one kind of marketLimit 2,25,000, with this order 3,00,000 (Crypto)${part}`,
      `Share in one currencyLimit 2,25,000, with this order 3,00,000 (Not known)${part}`,
      `Share of one strategyLimit 90,000, with this order 1,00,000${part}`,
      `Share of positions that move togetherLimit 90,000, with this order 1,20,000${together}`,
    ]);
  });
});

describe("bot mandates (V3-13.07)", () => {
  it("shows every bound before approval, and can withdraw afterwards", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<RiskScreen />);
    await user.click((await screen.findAllByRole("button", { name: "Review" }))[0]!);
    const dialog = screen.getByRole("dialog", { name: "Approve this mandate" });
    expect(within(dialog).getByText("₹50,000.00")).toBeInTheDocument();
    expect(within(dialog).getByText("₹2,500.00")).toBeInTheDocument();
    expect(await within(dialog).findByText("RELIANCE")).toBeInTheDocument();
    expect(api.state.mandates[0]!.status).toBe("PROPOSED");
    await user.click(within(dialog).getByRole("button", { name: "Approve mandate" }));
    await waitFor(() => expect(api.state.mandates[0]!.status).toBe("APPROVED"));

    await user.click((await screen.findAllByRole("button", { name: "Withdraw" }))[0]!);
    await user.click(screen.getByRole("button", { name: "Withdraw mandate" }));
    await waitFor(() => expect(api.state.mandates[0]!.status).toBe("REVOKED"));
  });

  it("does not offer approval to the person who proposed it", async () => {
    const api = createFakeApi();
    api.state.mandates[0]!.proposed_by = IDS.user;
    renderScreen(<RiskScreen />, api);
    expect((await screen.findAllByRole("button", { name: "Withdraw" })).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Review" })).not.toBeInTheDocument();
  });
});
