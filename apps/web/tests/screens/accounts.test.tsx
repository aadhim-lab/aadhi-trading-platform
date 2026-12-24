import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { AccountsScreen } from "@/features/accounts";
import { AuditScreen } from "@/features/audit";
import { SettingsScreen } from "@/features/settings";
import { createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

describe("accounts screen (V3-03.01)", () => {
  it("lists paper and imported accounts and marks which are simulated", async () => {
    renderScreen(<AccountsScreen />);
    expect((await screen.findAllByText("Paper INR")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("Imported account (zerodha)").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Paper account").length).toBeGreaterThan(0);
  });

  it("creates a paper account, sending the cash as an exact decimal string (rule 4)", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<AccountsScreen />);
    await user.click(screen.getByRole("button", { name: "New paper account" }));
    await user.type(screen.getByLabelText("Name"), "Crypto practice");
    const cash = screen.getByLabelText("Starting cash");
    await user.clear(cash);
    await user.type(cash, "12abc");
    expect(screen.getByText(/Enter an amount above zero/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create account" })).toBeDisabled();
    await user.clear(cash);
    await user.type(cash, "2500000.50");
    await user.click(screen.getByRole("button", { name: "Create account" }));

    await waitFor(() => expect(api.state.accounts).toHaveLength(3));
    const sent = api.requests.find((item) => item.method === "POST" && item.path === "/v1/accounts")!;
    expect(sent.body).toEqual({
      name: "Crypto practice",
      kind: "PAPER",
      base_currency: "INR",
      starting_cash: { amount: "2500000.50", currency: "INR" },
    });
    expect(sent.headers.get("idempotency-key")).toMatch(/^web-/);
    expect((await screen.findAllByText("Crypto practice")).length).toBeGreaterThan(0);
  });
});

describe("audit trail (V3-04.08)", () => {
  it("pages through records, filters by action and checks the hash chain", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<AuditScreen />);
    await screen.findAllByText("account.created");
    expect(screen.getByRole("table").querySelectorAll("tbody tr")).toHaveLength(50);
    await user.click(screen.getByRole("button", { name: "Load older records" }));
    await waitFor(() => expect(screen.getByRole("table").querySelectorAll("tbody tr")).toHaveLength(60));
    expect(screen.queryByRole("button", { name: "Load older records" })).not.toBeInTheDocument();

    await user.type(screen.getByLabelText("Filter by action"), "risk.halt.created");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() => expect(screen.getByRole("table").querySelectorAll("tbody tr")).toHaveLength(20));
    expect(api.requests.at(-1)!.query.get("action")).toBe("risk.halt.created");

    await user.click(screen.getByRole("button", { name: "Check integrity" }));
    expect(await screen.findByText(/Intact\. 60 records were checked/)).toBeInTheDocument();
  });
});

describe("settings", () => {
  it("shows the profile and signs another device out", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<SettingsScreen theme="system" />);
    expect(await screen.findByText("Rao Capital")).toBeInTheDocument();
    expect(screen.getByText("Workspace admin")).toBeInTheDocument();
    expect(screen.getByText("Live trading is off")).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Sign out Pixel 9" }));
    await waitFor(() => expect(api.state.sessions).toHaveLength(1));
    expect(screen.queryByRole("button", { name: /Sign out Chrome/ })).not.toBeInTheDocument();
  });

  it("shows an administrator what the workspace used, and nobody else (V3-06.21)", async () => {
    const { unmount } = renderScreen(<SettingsScreen theme="system" />);
    const card = (await screen.findByRole("heading", { name: "Use in the last 30 days" })).closest("section")!;
    expect(await within(card).findByText("Simulated fills", { selector: "dt" })).toBeInTheDocument();
    expect(within(card).getAllByText("1,200").length).toBeGreaterThan(0);
    unmount();
    const api = createFakeApi();
    api.state.me.membership.roles = ["RETAIL_TRADER"];
    renderScreen(<SettingsScreen theme="system" />, api);
    expect(await screen.findByText("Rao Capital")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /Use in the last/ })).not.toBeInTheDocument();
  });

  it("switches the theme and remembers it", async () => {
    const user = userEvent.setup();
    renderScreen(<SettingsScreen theme="system" />);
    await user.click(screen.getByRole("radio", { name: "Dark" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(document.cookie).toContain("aq_theme=dark");
    await user.click(screen.getByRole("radio", { name: "Match device" }));
    expect(document.documentElement.dataset.theme).toBeUndefined();
  });
});
