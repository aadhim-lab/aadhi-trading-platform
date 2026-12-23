import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { EmergencyStopButton } from "@/features/emergency-stop";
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
    expect(screen.getAllByText("Max order notional").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Approved").length).toBeGreaterThan(0);
  });
});
