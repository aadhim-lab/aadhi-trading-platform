import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { NewBotScreen } from "@/features/bot-create";
import { BotScreen, BotsScreen, scheduleText } from "@/features/bots";
import { IDS, createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const T0 = "2026-12-24T09:15:00Z";
const version: Schemas["StrategyVersion"] = {
  strategy_version_id: "stv_1",
  strategy_id: "stg_1",
  version: 2,
  spec: { kind: "TREND_FOLLOWING", interval: "1m", params: { indicators: { fast: { period: 20 } } }, tunable: { "params.indicators.fast.period": [10, 20] } },
  spec_hash: "b".repeat(64),
  sdk_version: "1",
  created_by: IDS.user,
  created_at: T0,
  review: { status: "APPROVED", spec_hash: "b".repeat(64), decided_by: IDS.user, decided_at: T0, independent: false },
};

function withStrategy(role: Schemas["Role"] = "RETAIL_TRADER"): FakeApi {
  const api = createFakeApi();
  api.state.me.membership.roles = [role];
  api.state.bots = [];
  api.state.mandates = [];
  api.state.strategies = [
    { strategy_id: "stg_1", tenant_id: IDS.tenant, name: "Trend one", kind: "TREND_FOLLOWING", status: "DRAFT", created_by: IDS.user, created_at: T0, summary: "Buy when fast crosses slow.", versions: [structuredClone(version)], current_version_id: "stv_1" },
  ];
  return api;
}

function running(over: Partial<Schemas["Bot"]> = {}, status: Schemas["Mandate"]["status"] = "APPROVED"): FakeApi {
  const api = withStrategy();
  const inr = (amount: string) => ({ amount, currency: "INR" });
  api.state.mandates = [
    {
      mandate_id: "mdt_1",
      account_id: IDS.paper,
      version: 1,
      status,
      proposed_by: IDS.user,
      created_at: T0,
      terms: { account_id: IDS.paper, strategy_version_ids: ["stv_1"], instrument_ids: [IDS.instrument], mode: "PAPER", max_capital: inr("100000"), max_loss: inr("5000"), expires_at: "2027-01-31T10:00:00Z" },
    },
  ];
  api.state.bots = [
    {
      bot_id: "bot_1",
      name: "Minute trend",
      account_id: IDS.paper,
      kind: "TREND_FOLLOWING",
      strategy_version_id: "stv_1",
      mandate_id: "mdt_1",
      instrument_ids: [IDS.instrument],
      schedule: { kind: "CONTINUOUS", timezone: "Asia/Kolkata" },
      state: "RUNNING",
      capital: inr("100000"),
      cash: inr("40000.25"),
      fees_paid: inr("12.50"),
      realized_pnl: inr("-150.75"),
      holdings: [{ instrument_id: IDS.instrument, quantity: "20", average_cost: inr("2950.20"), simulated: true }],
      recent_activity: [
        { at: T0, bar_at: T0, outcome: "ORDERED", summary: "Buy 20: the fast average crossed above the slow one.", order_ids: [api.state.orders[0]!.order_id], alert: false, simulated: true },
        { at: T0, bar_at: T0, outcome: "NO_ACTION", summary: "No rule asked for a trade on this candle.", alert: false, simulated: true },
      ],
      created_at: T0,
      mode: "PAPER",
      simulated: true,
      ...over,
    },
  ];
  return api;
}

describe("creating a bot (V3-01.05, V3-13.07)", () => {
  async function fill(user: ReturnType<typeof userEvent.setup>) {
    await user.type(await screen.findByLabelText("Name"), "Minute trend");
    await user.click((await within(await screen.findByRole("list", { name: "Matching instruments" })).findAllByRole("button"))[0]!);
  }

  it("sets bounds, approves them for one's own account and creates the bot stopped", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<NewBotScreen strategyId="stg_1" />, withStrategy());
    await fill(user);
    expect(screen.getByText(/have not been tested on past prices/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Fast period"), "10");
    const create = screen.getByRole("button", { name: "Create the bot" });
    expect(create).toBeDisabled();
    await user.click(screen.getByLabelText("I allow this bot to place simulated orders inside these bounds"));
    await waitFor(() => expect(create).toBeEnabled());
    await user.click(create);
    await waitFor(() => expect(api.state.bots).toHaveLength(1));
    const mandate = api.state.mandates[0]!;
    expect(mandate).toMatchObject({ status: "APPROVED", terms: { mode: "PAPER", max_capital: { amount: "100000" }, max_loss: { amount: "5000" }, strategy_version_ids: ["stv_1"] } });
    expect(api.state.bots[0]).toMatchObject({
      state: "STOPPED",
      mandate_id: mandate.mandate_id,
      instrument_ids: mandate.terms.instrument_ids,
      parameters: { capital: { amount: "100000" }, tunable: { "params.indicators.fast.period": 10 } },
    });
  });

  it("asks for two listings for a price gap bot and says what a gain does not show (V3-22.06)", async () => {
    const user = userEvent.setup();
    const api = withStrategy();
    api.state.strategies[0]!.kind = "ARBITRAGE";
    api.state.strategies[0]!.versions[0]!.spec = { kind: "ARBITRAGE", params: { stock_pct: "50" } };
    renderScreen(<NewBotScreen strategyId="stg_1" />, api);
    await fill(user);
    await user.click(screen.getByLabelText("I allow this bot to place simulated orders inside these bounds"));
    expect(screen.getByRole("button", { name: "Create the bot" })).toBeDisabled();
    expect(screen.getByText(/a gain here says nothing about a real market/)).toBeInTheDocument();
    expect(screen.queryByText(/have not been tested on past prices/)).not.toBeInTheDocument();
    expect(screen.getByText(/It compares the prices at every look/)).toBeInTheDocument();
  });

  it("only proposes the bounds in an organisation", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<NewBotScreen strategyId="" />, withStrategy("PORTFOLIO_MANAGER"));
    await fill(user);
    await user.click(screen.getByLabelText("I propose these bounds for approval"));
    await user.click(screen.getByRole("button", { name: "Create the bot" }));
    await waitFor(() => expect(api.state.bots).toHaveLength(1));
    expect(api.state.mandates[0]!.status).toBe("PROPOSED");
  });

  it("withdraws the permission when the bot is refused, and shows why", async () => {
    const user = userEvent.setup();
    const api = withStrategy();
    api.failNext("POST", "/v1/bots", { status: 409, code: "CONFLICT", detail: "This strategy is suspended, so no bot can be made from it." });
    renderScreen(<NewBotScreen strategyId="" />, api);
    await fill(user);
    await user.click(screen.getByLabelText("I allow this bot to place simulated orders inside these bounds"));
    await user.click(screen.getByRole("button", { name: "Create the bot" }));
    expect(await screen.findByText(/This strategy is suspended/)).toBeInTheDocument();
    expect(api.state.bots).toHaveLength(0);
    expect(api.state.mandates[0]!.status).toBe("REVOKED");
  });

  it("offers the money and the loss the strategy is written for, and no more (V3-08.01)", async () => {
    const user = userEvent.setup();
    const api = withStrategy();
    const inr = (amount: string) => ({ amount, currency: "INR" });
    api.state.strategies[0]!.versions[0]!.spec = { ...version.spec, goal: { market: "SHARES", objective: "FOLLOW_RISES", capital: inr("40000"), max_loss: inr("2000") } };
    renderScreen(<NewBotScreen strategyId="stg_1" />, api);
    const capital = await screen.findByLabelText(/^Money it may use/);
    const loss = screen.getByLabelText(/^Largest loss/);
    expect(capital).toHaveValue("40000");
    expect(loss).toHaveValue("2000");
    await user.type(capital, "0");
    expect(screen.getByText("This strategy is written for at most 40000 INR.")).toBeInTheDocument();
    await user.type(loss, "0");
    expect(screen.getByText("This strategy may lose at most 2000 INR.")).toBeInTheDocument();
  });

  it("refuses a largest loss above the money it may use", async () => {
    const user = userEvent.setup();
    renderScreen(<NewBotScreen strategyId="" />, withStrategy());
    await fill(user);
    await user.clear(screen.getByLabelText("Largest loss (INR)"));
    await user.type(screen.getByLabelText("Largest loss (INR)"), "100000.01");
    await user.click(screen.getByLabelText("I allow this bot to place simulated orders inside these bounds"));
    expect(screen.getByText(/not more than the money it may use/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create the bot" })).toBeDisabled();
  });
});

describe("one bot (V3-01.05)", () => {
  it("shows its own money, what it holds and every pass with its reason, labelled simulated", async () => {
    renderScreen(<BotScreen botId="bot_1" />, running());
    expect(await screen.findByRole("heading", { name: "Minute trend" })).toBeInTheDocument();
    expect(screen.getAllByText("Simulated").length).toBeGreaterThan(0);
    expect(screen.getByText("₹40,000.25")).toBeInTheDocument();
    expect(screen.getByText(/\u2212₹150\.75/)).toHaveTextContent("(loss)");
    expect(screen.getByText("No rule asked for a trade on this candle.")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Trend one, version 2" })).toHaveAttribute("href", "/strategies/stg_1");
    expect(await screen.findByText("₹5,000.00")).toBeInTheDocument();
  });

  it("shows what a price gap bot compared, with the costs and why each gap was left (V3-22.06)", async () => {
    const other = "ins_00000000000000000000000002";
    const gaps: Schemas["BotPriceGaps"] = {
      looks: 40,
      gaps_seen: 3,
      gaps_gone: 1,
      trades: 2,
      failed_sales: 0,
      result_after_real_costs: { amount: "84.20", currency: "INR" },
      asked_pct: "0.25",
      as_of: T0,
      routes: [
        { buy_instrument_id: IDS.instrument, sell_instrument_id: other, gap_pct: "0.4", costs_pct: "0.32", net_pct: "0.08", pays: false, reason: "Less would be left than the bot asks for.", simulated: true },
        { buy_instrument_id: other, sell_instrument_id: IDS.instrument, gap_pct: null, costs_pct: null, net_pct: null, pays: false, reason: "The two prices are not of the same moment.", simulated: true },
      ],
      stop_note: "The stop cannot be checked now, because SIMBANK has no usable price on any exchange here.",
      statement: "The gaps on the simulated exchanges are made by us.",
      simulated: true,
    };
    renderScreen(<BotScreen botId="bot_1" />, running({ kind: "ARBITRAGE", price_gaps: gaps }));
    expect(await screen.findByRole("heading", { name: "Price gaps" })).toBeInTheDocument();
    expect(screen.getByText("2 ways round compared, none would pay.")).toBeInTheDocument();
    expect(screen.getAllByText("Less would be left than the bot asks for.").length).toBeGreaterThan(0);
    expect(screen.getAllByText("0.32%").length).toBeGreaterThan(0);
    expect(screen.getByText(/made by us/)).toBeInTheDocument();
    expect(screen.getByText(/The stop cannot be checked now/)).toBeInTheDocument();
  });

  it("asks before stopping, says what happens to its holdings, and stops", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<BotScreen botId="bot_1" />, running());
    await user.click(await screen.findByRole("button", { name: "Stop" }));
    expect(screen.getByText(/What it holds is kept in the account/)).toBeInTheDocument();
    expect(api.state.bots[0]!.state).toBe("RUNNING");
    await user.click(screen.getByRole("button", { name: "Stop this bot" }));
    expect(await screen.findByText("Stopped")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Start" })).toBeInTheDocument();
  });

  it("shows why a bot was halted and why it cannot resume yet", async () => {
    const user = userEvent.setup();
    const api = running({ state: "HALTED", state_reason: "Trading is halted for this account by the risk service." });
    api.failNext("POST", "/v1/bots/bot_1/resume", { status: 409, code: "CONFLICT", detail: "Trading is halted for this account by the risk service. The bot stays as it is." });
    renderScreen(<BotScreen botId="bot_1" />, api);
    expect(await screen.findByText("Trading is halted for this account by the risk service.")).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Resume" }));
    await user.click(screen.getByRole("button", { name: "Resume this bot" }));
    expect(await screen.findByText(/The bot stays as it is/)).toBeInTheDocument();
  });

  it("does not offer a start before its permission is approved", async () => {
    renderScreen(<BotScreen botId="bot_1" />, running({ state: "STOPPED" }, "PROPOSED"));
    expect(await screen.findByText(/has to approve this before the bot can start/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start" })).toBeDisabled();
  });

  it("gives no controls to a role that cannot trade", async () => {
    const api = running();
    api.state.me.membership.roles = ["AUDITOR_READ_ONLY" as Schemas["Role"]];
    renderScreen(<BotScreen botId="bot_1" />, api);
    await screen.findByText("Running");
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
  });
});

describe("a bot of an autopilot (V3-09.25)", () => {
  it("says why it waits and leads to the autopilot, on its page and in the list", async () => {
    const waiting = { guided_start_id: "gst_1", stand_by_reason: "The autopilot has named another strategy, so this bot buys nothing." };
    const first = renderScreen(<BotScreen botId="bot_1" />, running(waiting));
    expect(await screen.findByText(/Waiting: The autopilot has named another strategy/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "See the autopilot this bot belongs to" })).toHaveAttribute("href", "/start?plan=gst_1");
    first.unmount();
    renderScreen(<BotsScreen />, running(waiting));
    expect((await screen.findAllByText("Waiting")).length).toBeGreaterThan(0);
  });
});

describe("the list of bots", () => {
  it("shows each bot with its status and result after costs", async () => {
    renderScreen(<BotsScreen />, running());
    const table = within(await screen.findByRole("table", { name: "Bots" }));
    expect(table.getByRole("link", { name: "Minute trend" })).toHaveAttribute("href", "/bots/bot_1");
    expect(table.getByText("Running")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "New bot" })).toHaveAttribute("href", "/bots/new");
  });

  it("shows an old bot too when there are more than one answer of the server holds", async () => {
    const api = running();
    const old = api.state.bots[0]!;
    api.state.bots = [...Array.from({ length: 230 }, (_, at) => ({ ...old, bot_id: `bot_new_${at}`, name: `Newer ${at}` })), old];
    renderScreen(<BotsScreen />, api);
    const table = within(await screen.findByRole("table", { name: "Bots" }));
    expect(table.getByText("Minute trend")).toBeInTheDocument();
    expect(table.getByText("Newer 0")).toBeInTheDocument();
  });

  it("says the schedule in words", () => {
    expect(scheduleText({ kind: "INTERVAL", interval_seconds: 900, timezone: "Asia/Kolkata" })).toBe("Every 15 minutes");
    expect(scheduleText({ kind: "CRON", cron: "5 9 * * *", timezone: "Asia/Kolkata" })).toBe("Once a day at 09:05 (Asia/Kolkata)");
    expect(scheduleText({ kind: "CRON", cron: "5 9 * * 1", timezone: "Asia/Kolkata" })).toBe("5 9 * * 1 (Asia/Kolkata)");
  });
});

describe("a bot whose money rests on restricted prices (V3-14.05)", () => {
  const line = "Contains figures derived from CoinDCX prices. Not for sharing.";

  it("carries the provider's line in the list and beside its own money", async () => {
    const list = renderScreen(<BotsScreen />, running({ sharing_notice: line }));
    expect(within(await screen.findByRole("table", { name: "Bots" })).getAllByText(line)).toHaveLength(1);
    list.unmount();
    renderScreen(<BotScreen botId="bot_1" />, running({ sharing_notice: line }));
    expect(await screen.findAllByText(line)).toHaveLength(1);
  });
});
