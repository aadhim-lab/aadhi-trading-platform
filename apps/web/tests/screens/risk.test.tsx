import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { EmergencyStopButton } from "@/features/emergency-stop";
import { LossLimitsCard } from "@/features/loss-limits";
import { RiskScreen } from "@/features/risk";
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
