import type { Schemas } from "@aadhi/contracts";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { Frame } from "@/components/shell/app-shell";
import { HomeScreen } from "@/features/home";
import { brand } from "@/lib/brand";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

describe("home screen (V3-03.13)", () => {
  it("shows equity, profit and loss, exposure, open orders, bots and stop status from the API", async () => {
    renderScreen(<HomeScreen />);
    expect(await screen.findByText("₹10,12,345.60")).toBeInTheDocument();
    expect(screen.getByText("₹8,12,340.25")).toBeInTheDocument();
    expect(screen.getAllByText("₹2,00,005.35")).toHaveLength(2);
    expect(await screen.findByText("3 open")).toBeInTheDocument();
    expect(await screen.findByText("Nifty trend follower")).toBeInTheDocument();
    expect(await screen.findByText("Not active")).toBeInTheDocument();
  });

  it("marks profit and loss with a sign and a spoken word, not colour alone (V3-03.15)", async () => {
    renderScreen(<HomeScreen />);
    const gain = await screen.findByText(/\+₹15,230\.10/);
    expect(gain).toHaveTextContent("(gain)");
    expect(screen.getByText(/\u2212₹2,884\.50/)).toHaveTextContent("(loss)");
  });

  it("shows today's loss against its limit, and says when a limit is reached (V3-03.13)", async () => {
    const api = createFakeApi();
    api.state.riskStatus = { state: "REACHED", daily_loss: { amount: "26000", currency: "INR" }, day_pnl: { amount: "-26000", currency: "INR" } };
    renderScreen(<HomeScreen />, api);
    const card = (await screen.findByRole("heading", { name: "Loss limits" })).closest("section")!;
    expect(await within(card).findByText("₹26,000.00")).toBeInTheDocument();
    expect(within(card).getByText("₹25,000.00")).toBeInTheDocument();
    expect(within(card).getByText("Limit reached")).toBeInTheDocument();
  });

  it("tells what a role does not include from what does not exist yet", async () => {
    const api = createFakeApi();
    api.state.me.surfaces = [
      { surface: "audit_trail", enabled: false, reason_code: "ROLE_NOT_PERMITTED" },
      { surface: "broker_connections", enabled: false, reason_code: "NOT_IN_BETA" },
    ];
    renderScreen(<HomeScreen />, api);
    expect((await screen.findByText("Audit trail")).closest("li")).toHaveTextContent("Not part of your role");
    expect(screen.getByText("Broker connections").closest("li")).toHaveTextContent("Not available yet");
  });

  it("never shows an unknown loss as zero", async () => {
    const api = createFakeApi();
    api.state.riskStatus = { state: "UNKNOWN", unknown_reason: "ACCOUNT_VALUE_UNAVAILABLE", daily_loss: null, day_pnl: null, day_start_equity: null, equity: null, drawdown_pct: null };
    renderScreen(<HomeScreen />, api);
    const card = (await screen.findByRole("heading", { name: "Loss limits" })).closest("section")!;
    expect(await within(card).findByText(/refused until the figures are known/)).toBeInTheDocument();
    expect(within(card).getAllByText("Not known")).toHaveLength(4);
    expect(within(card).queryByText("₹0.00")).not.toBeInTheDocument();
  });

  it("labels simulated results as simulated (rule 7, V3-03.12)", async () => {
    renderScreen(<HomeScreen />);
    await screen.findByText("₹10,12,345.60");
    const card = screen.getByRole("heading", { name: "Account value" }).closest("section")!;
    expect(within(card).getByText(brand.simulatedLabel)).toBeInTheDocument();
    expect(within(card).getByText(/As of/)).toBeInTheDocument();
  });

  it("makes paused bots and unknown orders plain to see (V3-04.16)", async () => {
    renderScreen(<HomeScreen />);
    expect(await screen.findByText("Paused")).toBeInTheDocument();
    expect((await screen.findAllByText("Unknown, being reconciled")).length).toBeGreaterThan(0);
    expect((await screen.findAllByText("Rejected")).length).toBeGreaterThan(0);
  });

  it("shows an error with the support reference and no figures when the ledger fails", async () => {
    const api = createFakeApi();
    api.failNext("GET", `/v1/accounts/${api.state.accounts[0]!.account_id}/portfolio`, {
      status: 503,
      code: "DEPENDENCY_UNAVAILABLE",
    });
    renderScreen(<HomeScreen />, api);
    expect(await screen.findByText("Could not load the account value")).toBeInTheDocument();
    expect(screen.getByText("Reference req-test-1")).toBeInTheDocument();
    expect(screen.queryByText("₹10,12,345.60")).not.toBeInTheDocument();
    expect(await screen.findByText("3 open")).toBeInTheDocument();
  });

  it("leads a newcomer to the two questions, and offers a paper account beside them", async () => {
    const api = createFakeApi();
    api.state.accounts = [];
    renderScreen(<HomeScreen />, api);
    expect(await screen.findByRole("link", { name: "Start with two questions" })).toHaveAttribute("href", "/start");
    expect(await screen.findByRole("link", { name: "Create a paper account" })).toHaveAttribute("href", "/accounts");
  });
});

describe("app shell (V3-03.12)", () => {
  it("shows the simulated banner, the navigation and the emergency stop on every screen", async () => {
    renderScreen(
      <Frame>
        <p>content</p>
      </Frame>,
    );
    expect(screen.getByText(/Paper trading only\. Live trading is off\./)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Emergency stop" })).toBeInTheDocument();
    const nav = screen.getAllByRole("navigation", { name: "Main" })[0]!;
    expect(within(nav).getByRole("link", { name: "Home" })).toHaveAttribute("aria-current", "page");
    expect(await within(nav).findByRole("link", { name: "Audit trail" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Skip to content" })).toHaveAttribute("href", "#main");
  });

  it("hides the audit trail from roles that would be refused", async () => {
    const api = createFakeApi();
    api.state.me.membership.roles = ["RETAIL_TRADER"];
    renderScreen(
      <Frame>
        <p>content</p>
      </Frame>,
      api,
    );
    await screen.findByText("Asha Rao");
    expect(screen.queryByRole("link", { name: "Audit trail" })).not.toBeInTheDocument();
  });

  it("keeps the phone tab bar to four sections and puts the rest behind More", async () => {
    const user = userEvent.setup();
    renderScreen(
      <Frame>
        <p>content</p>
      </Frame>,
    );
    await screen.findByText("Asha Rao");
    const tabs = screen.getAllByRole("navigation", { name: "Main" })[1]!;
    await within(tabs).findByRole("button", { name: "More" });
    expect(within(tabs).getAllByRole("link").map((link) => link.textContent)).toEqual(["Home", "Markets", "Trade", "Portfolio"]);
    await user.click(within(tabs).getByRole("button", { name: "More" }));
    const sheet = screen.getByRole("dialog", { name: "More" });
    expect(within(sheet).getAllByRole("link").map((link) => link.textContent)).toEqual(["Guided start", "Strategies", "Bots", "Accounts", "Costs", "Reports", "Assistant", "Risk", "People", "Audit trail", "User guide", "Settings"]);
  });

  it("says on every screen when trading is stopped", async () => {
    const api = createFakeApi();
    await api.handle(
      new Request("http://web.test/api/v1/risk/halts", {
        method: "POST",
        headers: { "idempotency-key": "web-0123456789abcdef" },
        body: JSON.stringify({ scope: "TENANT", reason: "drill" }),
      }),
    );
    renderScreen(
      <Frame>
        <p>content</p>
      </Frame>,
      api,
    );
    expect(await screen.findByText(/Trading is stopped: whole workspace/)).toBeInTheDocument();
  });
});

const step = (over: Partial<Schemas["NextStep"]>): Schemas["NextStep"] => ({ code: "BOT_STOPPED", kind: "ACT", title: "Trend bot stopped by itself", text: "Its prices were too old.", action: null, subject_id: null, simulated: true, ...over });

describe("what to do next (V3-03.13)", () => {
  it("says what holds the person up, with one button that leads to it", async () => {
    const api = createFakeApi();
    api.state.nextSteps = [
      step({ action: "OPEN_BOT", subject_id: "bot_1" }),
      step({ code: "ORDER_REFUSED", title: "Your last order was refused", action: "OPEN_ORDER", subject_id: "ord_1" }),
      step({ code: "PAUSED_AFTER_LOSSES", kind: "WAIT", title: "Buying is paused" }),
      step({ code: "SOMETHING_NEW", kind: "OFFER", title: "A later version added this", action: "NOT_KNOWN_HERE" }),
    ];
    renderScreen(<HomeScreen />, api);
    const card = within((await screen.findByRole("heading", { name: "What to do next" })).closest("section")!);
    expect(card.getAllByRole("listitem")).toHaveLength(4);
    expect(card.getByRole("link", { name: "Open the bot" })).toHaveAttribute("href", "/bots/bot_1");
    expect(card.getByRole("link", { name: "See why" })).toHaveAttribute("href", "/trade?order=ord_1");
    // A step with nothing to press, or one this version does not know, shows its words only.
    expect(card.getAllByRole("link")).toHaveLength(2);
    expect(card.getByText("Buying is paused")).toHaveTextContent("Nothing to do: Buying is paused");
    expect(api.requests.find((item) => item.path === "/v1/assistant/next-steps")!.query.get("account_id")).toBe(IDS.paper);
  });

  it("sets careful limits in one press, and only after the person has seen them", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.policies = {};
    api.state.nextSteps = [step({ code: "NO_LIMITS", title: "No risk limits are set", action: "SET_LIMITS" })];
    renderScreen(<HomeScreen />, api);
    await user.click(await screen.findByRole("button", { name: "See careful limits" }));
    const dialog = within(screen.getByRole("dialog", { name: /Careful limits for/ }));
    expect(await dialog.findByText("Largest single order")).toBeInTheDocument();
    expect(dialog.getByText("₹1,00,000.00")).toBeInTheDocument();
    expect(api.requests.filter((item) => item.method !== "GET")).toHaveLength(0);
    api.state.nextSteps = [];
    await user.click(dialog.getByRole("button", { name: "Use these limits" }));
    await waitFor(() => expect(screen.queryByRole("heading", { name: "What to do next" })).not.toBeInTheDocument());
    const sent = api.requests.filter((item) => item.method === "PUT");
    expect(sent).toHaveLength(1);
    expect(sent[0]!.headers.get("if-match")).toBe('"0"');
    expect(api.state.policies[IDS.paper]!.limits.max_order_notional.amount).toBe("100000");
  });

  it("does not call it well when a part of the platform did not answer", async () => {
    const api = createFakeApi();
    api.state.nextStepsComplete = false;
    renderScreen(<HomeScreen />, api);
    expect(await screen.findByText(/did not answer just now/)).toBeInTheDocument();
  });

  it("says so when the check itself fails", async () => {
    const api = createFakeApi();
    api.failNext("GET", "/v1/assistant/next-steps", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<HomeScreen />, api);
    expect(await screen.findByText("Could not load what to do next")).toBeInTheDocument();
  });

  it("answers from a button on every screen, and asks only when it is pressed", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(
      <Frame>
        <p>content</p>
      </Frame>,
    );
    await screen.findByText("Asha Rao");
    const asked = () => api.requests.filter((item) => item.path === "/v1/assistant/next-steps");
    expect(asked()).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "What to do next" }));
    const dialog = within(screen.getByRole("dialog", { name: "What to do next" }));
    expect(await dialog.findByText(/Nothing is waiting for you on this account/)).toBeInTheDocument();
    expect(dialog.getByRole("link", { name: "Ask the assistant" })).toHaveAttribute("href", "/assistant");
    expect(asked()).toHaveLength(1);
  });

  it("says how many simulated prices are current", async () => {
    renderScreen(<HomeScreen />);
    expect(await screen.findByText(/\d+ of \d+ current/)).toBeInTheDocument();
  });
});

describe("connection (V3-04.12)", () => {
  it("says when the browser is offline and that nothing is queued", async () => {
    renderScreen(
      <Frame>
        <p>Content</p>
      </Frame>,
    );
    expect(screen.queryByText(/You are offline/)).not.toBeInTheDocument();
    const online = Object.getOwnPropertyDescriptor(Navigator.prototype, "onLine")!;
    Object.defineProperty(navigator, "onLine", { configurable: true, get: () => false });
    act(() => void window.dispatchEvent(new Event("offline")));
    expect(await screen.findByText(/nothing you send now will arrive later/)).toBeInTheDocument();
    Object.defineProperty(navigator, "onLine", { configurable: true, get: online.get!.bind(navigator) });
    act(() => void window.dispatchEvent(new Event("online")));
    expect(screen.queryByText(/You are offline/)).not.toBeInTheDocument();
  });
});
