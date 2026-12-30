import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { GuidedStartScreen } from "@/features/guided-start";
import { screenOf } from "@/lib/screens";
import { IDS, createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const T0 = "2026-12-24T09:15:00Z";
const inr = (amount: string) => ({ amount, currency: "INR" });
const HASH = "c".repeat(64);

function candidate(over: Partial<Schemas["GuidedStartCandidate"]>): Schemas["GuidedStartCandidate"] {
  return {
    candidate_id: "CRYPTO_SPOT:trend-moving-average-cross",
    market: "CRYPTO_SPOT",
    template_id: "trend-moving-average-cross",
    title: "Trend following: moving-average cross",
    description: "Buy when a fast average of the price crosses above a slow one.",
    risks: ["Loses in sideways markets."],
    instrument_id: IDS.instrument,
    symbol: "BTCINR",
    strategy_id: "stg_g1",
    strategy_version_id: "stv_g1",
    spec_hash: HASH,
    backtest_id: "bt_g1",
    status: "TESTED",
    verdict: "NOT_PROFITABLE_AFTER_COSTS",
    suitable: false,
    checks: [
      { code: "TESTED", passed: true, plain: "It was tested on past prices it was not tuned on." },
      { code: "RESEARCH_GATE", passed: false, plain: "After costs the strategy did not beat leaving the money in cash." },
      { code: "FALL_WITHIN_ACCEPTED_LOSS", passed: false, plain: "In the test its value fell by at most 37.04%. You accept 10%. That is more than you accept." },
    ],
    tested_from: "2024-06-01T00:00:00Z",
    tested_to: "2026-12-24T00:00:00Z",
    result_after_costs: inr("-3242.31"),
    costs: inr("358.97"),
    return_pct: "-32.4231",
    buy_and_hold_return_pct: "98.7363",
    worst_fall_pct: "37.0407",
    worst_fall: inr("3704.07"),
    trades: 34,
    attempts_before_this: 0,
    data_source: "SYNTHETIC",
    simulated: true,
    ...over,
  };
}

function plan(over: Partial<Schemas["GuidedStartPlan"]> = {}): Schemas["GuidedStartPlan"] {
  const candidates = [
    candidate({}),
    candidate({
      candidate_id: "SHARES:breakout-channel",
      market: "SHARES",
      template_id: "breakout-channel",
      title: "Breakout: new high",
      symbol: "SIMINDEXETF",
      strategy_id: "stg_g2",
      strategy_version_id: "stv_g2",
      backtest_id: "bt_g2",
      verdict: "BASELINE_STRONGER",
      result_after_costs: inr("404.17"),
      worst_fall_pct: "15.8785",
      worst_fall: inr("1587.85"),
    }),
  ];
  return {
    guided_start_id: "gst_1",
    status: "DONE",
    request: { amount: inr("10000"), max_loss_pct: "10" },
    limits: {
      capital: inr("10000"),
      bot_capital: inr("9523.80"),
      possible_loss: inr("1000.00"),
      loss_limit: inr("500.00"),
      stop_loss_pct: "5",
      permission_days: 30,
      statement: "Together they aim at a loss of at most 1000.00 INR. That is an aim, not a guarantee.",
    },
    rules_version: "guided-start@1",
    candidates,
    candidates_tried: candidates.length,
    outcome: "NONE_SUITABLE",
    suggested_candidate_id: null,
    practice_candidate_id: "SHARES:breakout-channel",
    plain_reason: "No strategy passed. 2 were tested with your amount on past prices, after costs, and none passed every check, so none is suggested.",
    notes: ["It is not a forecast."],
    created_by: IDS.user,
    created_at: T0,
    simulated: true,
    ...over,
  };
}

function suggestedPlan(): Schemas["GuidedStartPlan"] {
  const base = plan();
  const passed = candidate({
    verdict: "PASSES_RESEARCH_GATE",
    suitable: true,
    checks: [{ code: "TESTED", passed: true, plain: "It was tested." }],
    result_after_costs: inr("612.40"),
    worst_fall_pct: "6.9",
    worst_fall: inr("690.00"),
  });
  return {
    ...base,
    candidates: [passed, base.candidates[1]!],
    outcome: "SUGGESTED",
    suggested_candidate_id: passed.candidate_id,
    practice_candidate_id: null,
    plain_reason: "2 strategies were tested. 'Trend following: moving-average cross' on BTCINR passed the research check and fell least in its test. That is not a forecast of profit.",
  };
}

/** A workspace that holds a finished guided start, its strategies and risk limits. */
function world(kept: Schemas["GuidedStartPlan"], role: Schemas["Role"] = "RETAIL_TRADER"): FakeApi {
  const api = createFakeApi();
  api.state.me.membership.roles = [role];
  api.state.bots = [];
  api.state.mandates = [];
  api.state.guidedStarts = [kept];
  api.state.nextGuidedStart = kept;
  api.state.strategies = kept.candidates.map((item) => ({
    strategy_id: item.strategy_id,
    tenant_id: IDS.tenant,
    name: `Guided start: ${item.symbol}`,
    kind: "TREND_FOLLOWING",
    status: "DRAFT",
    created_by: IDS.user,
    created_at: T0,
    summary: "Buy when the fast average crosses above the slow one. Sell 5% below the cost.",
    versions: [{ strategy_version_id: item.strategy_version_id, strategy_id: item.strategy_id, version: 1, spec: { kind: "TREND_FOLLOWING" }, spec_hash: item.spec_hash, sdk_version: "1", created_by: IDS.user, created_at: T0 }],
  }));
  api.state.policies[IDS.paper] = {
    policy_id: "rpl_1", account_id: IDS.paper, version: 1, effective_from: T0, created_by: IDS.user,
    limits: { max_order_notional: inr("100000"), max_position_notional: inr("300000"), max_gross_exposure: inr("900000"), max_daily_loss: inr("25000"), max_drawdown_pct: "20", max_leverage: "1" },
  };
  return api;
}

/** The owner of a personal workspace, whose account has no limits yet. */
function newcomer(kept = suggestedPlan()): FakeApi {
  const api = world(kept);
  api.state.me.membership.roles = ["RETAIL_TRADER", "RESEARCHER", "TENANT_ADMIN"];
  api.state.policies = {};
  return api;
}

/** The person sets up one bot of their own choice in place of the autopilot. */
async function oneBot(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Set up one bot myself instead" }));
}

describe("guided start (V3-08.10, V3-25.01)", () => {
  it("asks two things only and sends them as decimal strings", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<GuidedStartScreen planId={null} />, world(plan()));
    const amount = await screen.findByLabelText("Amount the bot may use (INR)");
    await user.clear(amount);
    const go = screen.getByRole("button", { name: "Test strategies for me" });
    expect(go).toBeDisabled();
    await user.type(amount, "25,000");
    await user.click(screen.getByLabelText("Larger: up to 20% of the amount"));
    expect(screen.getAllByRole("textbox")).toHaveLength(1);
    expect(screen.getAllByRole("radio")).toHaveLength(3);
    expect(screen.getByText(/No bot or strategy can promise a profit/)).toBeInTheDocument();
    await user.click(go);
    await waitFor(() => expect(api.requests.some((item) => item.method === "POST" && item.path === "/v1/guided-start/plans")).toBe(true));
    const sent = api.requests.find((item) => item.method === "POST" && item.path === "/v1/guided-start/plans")!;
    expect(sent.body).toEqual({ amount: { amount: "25000", currency: "INR" }, max_loss_pct: "20" });
    expect(sent.headers.get("idempotency-key")).toBeTruthy();
  });

  it("keeps the line a price provider asks for with the results", async () => {
    const line = "Contains figures derived from CoinDCX prices. Not for sharing.";
    renderScreen(<GuidedStartScreen planId="gst_1" />, world(plan({ sharing_notice: line })));
    expect(await screen.findByText(line)).toBeInTheDocument();
  });

  it("says first that no strategy passed, shows every one tested with its losses, and starts nothing", async () => {
    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(plan()));
    expect(await screen.findByText(/^No strategy passed\. 2 were tested/)).toBeInTheDocument();
    expect(screen.getByText("No strategy passed")).toBeInTheDocument();
    expect(screen.getByText(/Not trading is a decision too/)).toBeInTheDocument();
    // The loss in rupees comes from the server.
    expect(screen.getByText("Loss you accept").nextElementSibling).toHaveTextContent("₹1,000.00 (10%)");
    const tested = within(screen.getByRole("list", { name: "Strategies tested" })).getAllByRole("listitem").filter((item) => item.querySelector("dl"));
    expect(tested).toHaveLength(2);
    expect(tested[0]).toHaveTextContent("Did not pass");
    expect(tested[0]).toHaveTextContent("−₹3,242.31");
    expect(tested[0]).toHaveTextContent("₹3,704.07 (37.0407%)");
    expect(tested[0]).toHaveTextContent("After costs the strategy did not beat leaving the money in cash.");
    expect(tested[0]).toHaveTextContent("generated and hold no real pattern");
    expect(screen.queryByRole("button", { name: /Start the/ })).not.toBeInTheDocument();
    expect(screen.getAllByText("Simulated").length).toBeGreaterThan(0);
    expect(api.requests.filter((item) => item.method === "POST")).toHaveLength(0);
  });

  it("shows a long list one line each with its outcome, and the figures and reasons on request", async () => {
    const user = userEvent.setup();
    const base = suggestedPlan();
    const others = Array.from({ length: 19 }, (_, at) => ({ ...base.candidates[1]!, candidate_id: `other-${at}`, symbol: `COIN${at}INR` }));
    renderScreen(<GuidedStartScreen planId="gst_1" />, world(plan({ ...base, candidates: [base.candidates[0]!, ...others], candidates_tried: 20 })));
    const list = await screen.findByRole("list", { name: "Strategies tested" });
    const rows = [...list.children] as HTMLElement[];
    expect(rows).toHaveLength(20);
    // The one suggested is open; of every other the name and that it did not pass are in sight.
    expect(within(rows[0]!).getByText("Largest fall")).toBeVisible();
    for (const row of rows.slice(1)) expect(within(row).getByText("Did not pass")).toBeVisible();
    const reason = within(rows[7]!).getAllByRole("listitem", { hidden: true })[0]!;
    expect(reason).not.toBeVisible();
    await user.click(rows[7]!.querySelector("summary")!);
    expect(reason).toBeVisible();
    expect(within(rows[7]!).getByText("Largest fall")).toBeVisible();
  });

  it("runs the one that fell least as practice only when the person asks, and names the bot Practice", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(plan()));
    await oneBot(user);
    await user.click(await screen.findByRole("button", { name: "Set up a practice run" }));
    expect(await screen.findByText(/These rules did not pass their test, so the system does not suggest them/)).toBeInTheDocument();
    expect(await screen.findByText("Evidence Card")).toBeInTheDocument();
    const start = screen.getByRole("button", { name: "Start the practice bot" });
    expect(start).toBeDisabled();
    await user.click(screen.getByLabelText(/I understand this is practice with rules that did not pass/));
    await user.click(start);
    await waitFor(() => expect(api.state.bots[0]?.state).toBe("RUNNING"));
    expect(api.state.bots[0]).toMatchObject({ name: "Practice: Breakout on SIMINDEXETF", strategy_version_id: "stv_g2", schedule: { kind: "MARKET_HOURS" }, parameters: { capital: inr("9523.80") } });
    expect(api.requests.find((item) => item.path.endsWith("/decision"))!.body).toMatchObject({ decision: "APPROVE", note: "Practice run: these rules did not pass the research gate." });
  });

  it("offers no confirmation of one bot until the evidence has loaded, and loads it again when asked", async () => {
    const user = userEvent.setup();
    const api = world(suggestedPlan());
    api.failNext("GET", "/v1/strategies/stg_g1", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await oneBot(user);
    expect(await screen.findByText("Could not load the evidence")).toBeInTheDocument();
    expect(screen.getByText(/The bot cannot be started until this has loaded/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start the bot" })).not.toBeInTheDocument();
    expect(screen.queryByText("Evidence Card")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("button", { name: "Start the bot" })).toBeDisabled();
    expect(screen.getByText("Evidence Card")).toBeInTheDocument();
    expect(api.requests.filter((item) => item.method !== "GET")).toHaveLength(0);
  });

  it.each([
    ["the rules in words", "/v1/strategy-versions/stv_g1"],
    ["the risk limits", `/v1/risk/policies/${IDS.paper}`],
  ])("offers no confirmation at all until %s have loaded, and loads them again when asked", async (what, path) => {
    const user = userEvent.setup();
    const api = world(suggestedPlan());
    api.failNext("GET", path, { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    expect(await screen.findByText(`Could not load ${what}`)).toBeInTheDocument();
    expect(screen.getByText(/It cannot be started until this has loaded/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Turn on the autopilot" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("button", { name: "Turn on the autopilot" })).toBeDisabled();
    await oneBot(user);
    expect(await screen.findByRole("button", { name: "Start the bot" })).toBeDisabled();
    expect(api.requests.filter((item) => item.method !== "GET")).toHaveLength(0);
  });

  it("starts the suggested bot after one confirmation, through the person's own approval and limits", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(suggestedPlan()));
    expect(await screen.findByText("One strategy suggested")).toBeInTheDocument();
    await oneBot(user);
    expect(screen.queryByText("Practice run")).not.toBeInTheDocument();
    expect(await within(await screen.findByRole("region", { name: "The rules in words" })).findByText(/buys when the fast average crosses above the slow one/)).toBeInTheDocument();
    expect(screen.getByText(/as your own review, not an independent one/)).toBeInTheDocument();
    await user.click(screen.getByLabelText(/I have read the rules and the evidence/));
    await user.click(screen.getByRole("button", { name: "Start the bot" }));
    await waitFor(() => expect(api.state.bots[0]?.state).toBe("RUNNING"));
    const steps = api.requests.filter((item) => item.method === "POST").map((item) => item.path.replace(/(mdt|bot)_[^/]+/, "$1"));
    expect(steps).toEqual(["/v1/strategy-versions/stv_g1/decision", "/v1/mandates", "/v1/mandates/mdt/approve", "/v1/bots", "/v1/bots/bot/start"]);
    const keys = api.requests.filter((item) => item.method === "POST").map((item) => item.headers.get("idempotency-key"));
    expect(new Set(keys).size).toBe(5);
    expect(api.requests.find((item) => item.path.endsWith("/decision"))!.body).toMatchObject({ spec_hash: HASH, decision: "APPROVE", note: "Approved in the guided start." });
    expect(api.state.strategies[0]!.versions[0]!.review).toMatchObject({ status: "APPROVED", independent: false });
    expect(api.state.mandates[0]).toMatchObject({
      status: "APPROVED",
      terms: { mode: "PAPER", max_capital: inr("10000"), max_loss: inr("500.00"), strategy_version_ids: ["stv_g1"], instrument_ids: [IDS.instrument] },
    });
    expect(api.state.bots[0]).toMatchObject({ name: "Guided: Trend following on BTCINR", schedule: { kind: "CONTINUOUS" }, mandate_id: api.state.mandates[0]!.mandate_id });
  });

  it("carries on from a failed step with the same keys and does no step twice", async () => {
    const user = userEvent.setup();
    const api = world(suggestedPlan());
    api.failNext("POST", "/v1/bots", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await oneBot(user);
    await user.click(await screen.findByLabelText(/I have read the rules and the evidence/));
    await user.click(screen.getByRole("button", { name: "Start the bot" }));
    expect(await screen.findByText(/Steps already done are kept/)).toBeInTheDocument();
    expect(api.state.mandates).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Start the bot" }));
    await waitFor(() => expect(api.state.bots[0]?.state).toBe("RUNNING"));
    expect(api.state.mandates).toHaveLength(1);
    expect(api.state.mandates[0]!.status).toBe("APPROVED");
  });

  it("keeps the form and the way to carry on when the start and the reload after it both lose the connection", async () => {
    const user = userEvent.setup();
    const api = world(suggestedPlan());
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await oneBot(user);
    await user.click(await screen.findByLabelText(/I have read the rules and the evidence/));
    api.failNext("POST", "/v1/bots", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    api.failNext("GET", "/v1/strategies/stg_g1", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    api.failNext("GET", "/v1/strategy-versions/stv_g1", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    await user.click(screen.getByRole("button", { name: "Start the bot" }));
    expect(await screen.findByText(/Steps already done are kept/)).toBeInTheDocument();
    await waitFor(() => expect(api.requests.filter((item) => item.method === "GET" && item.path === "/v1/strategies/stg_g1").length).toBeGreaterThan(1));
    expect(screen.queryByText(/Nothing has been started/)).not.toBeInTheDocument();
    expect(screen.getByText("Evidence Card")).toBeInTheDocument();
    expect(api.state.mandates).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Start the bot" }));
    await waitFor(() => expect(api.state.bots[0]?.state).toBe("RUNNING"));
    expect(api.state.mandates).toHaveLength(1);
  });

  it("says when the bot was created but could not be started", async () => {
    const user = userEvent.setup();
    const api = world(suggestedPlan());
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await oneBot(user);
    await user.click(await screen.findByLabelText(/I have read the rules and the evidence/));
    api.state.bots = [];
    const original = api.handle.bind(api);
    api.handle = async (request) => (request.url.endsWith("/start") ? new Response(JSON.stringify({ type: "about:blank", title: "Conflict", status: 409, code: "CONFLICT", detail: "Trading is halted." }), { status: 409, headers: { "content-type": "application/problem+json" } }) : original(request));
    await user.click(screen.getByRole("button", { name: "Start the bot" }));
    expect(await screen.findByText(/it could not be started/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the bot" })).toHaveAttribute("href", `/bots/${api.state.bots[0]!.bot_id}`);
    expect(api.state.bots[0]!.state).toBe("STOPPED");
  });

  it("sets careful limits with the same one yes when the account has none", async () => {
    const user = userEvent.setup();
    const api = newcomer();
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    expect(await screen.findByText(/Your confirmation also sets these/)).toBeInTheDocument();
    const note = within(screen.getByRole("region", { name: "Limits of the account" }));
    // The figures stand open beside the confirmation: nothing has to be unfolded to see them.
    expect(note.getByText("Largest loss in one day")).toBeVisible();
    expect(note.getByText("Largest single order").closest("div")).toHaveTextContent("₹10,000.00");
    expect(api.requests.filter((item) => item.method !== "GET")).toHaveLength(0);
    await user.click(screen.getByLabelText(/I approve these rules as my own review/));
    await user.click(screen.getByRole("button", { name: "Turn on the autopilot" }));
    await waitFor(() => expect(api.state.bots.filter((item) => item.guided_start_id === "gst_1").length).toBeGreaterThan(0));
    const changes = api.requests.filter((item) => item.method !== "GET");
    // The limits come before anything that could trade, and only while there are none.
    expect(changes[0]!.path).toBe(`/v1/risk/policies/${IDS.paper}`);
    expect(changes[0]!.headers.get("if-match")).toBe('"0"');
    expect(changes.filter((item) => item.method === "PUT")).toHaveLength(1);
  });

  it("does not set the limits twice when a later step is refused", async () => {
    const user = userEvent.setup();
    const api = newcomer();
    api.failNext("POST", "/v1/mandates", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await user.click(await screen.findByLabelText(/I approve these rules as my own review/));
    await user.click(screen.getByRole("button", { name: "Turn on the autopilot" }));
    expect(await screen.findByText(/Steps already done are kept/)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText(/Your confirmation also sets these/)).not.toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "Turn on the autopilot" }));
    await waitFor(() => expect(api.state.bots.filter((item) => item.guided_start_id === "gst_1").length).toBeGreaterThan(0));
    expect(api.requests.filter((item) => item.method === "PUT")).toHaveLength(1);
    const decided = api.requests.filter((item) => item.path === "/v1/strategy-versions/stv_g1/decision").map((item) => item.headers.get("idempotency-key"));
    expect(new Set(decided).size).toBe(1);
  });

  it("sets the limits before one bot too", async () => {
    const user = userEvent.setup();
    const api = newcomer();
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await oneBot(user);
    await user.click(await screen.findByLabelText(/I have read the rules and the evidence/));
    await user.click(screen.getByRole("button", { name: "Start the bot" }));
    await waitFor(() => expect(api.requests.some((item) => item.path.endsWith("/start"))).toBe(true));
    expect(api.requests.filter((item) => item.method !== "GET")[0]!.method).toBe("PUT");
  });

  it("starts nothing while careful limits cannot be worked out", async () => {
    const api = newcomer();
    api.failNext("GET", `/v1/risk/policies/${IDS.paper}/suggestion`, { status: 422, code: "VALIDATION_FAILED" });
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    expect(await screen.findByText(/so every order would be refused/)).toBeInTheDocument();
    await userEvent.setup().click(screen.getByLabelText(/I approve these rules as my own review/));
    expect(screen.getByRole("button", { name: "Turn on the autopilot" })).toBeDisabled();
    expect(screen.getByRole("link", { name: "Open the Risk screen" })).toHaveAttribute("href", "/risk");
    await userEvent.setup().click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/Your confirmation also sets these/)).toBeInTheDocument();
    expect(api.requests.filter((item) => item.method !== "GET")).toHaveLength(0);
  });

  it("tells a person who may not set limits who does", async () => {
    const api = world(suggestedPlan());
    api.state.policies = {};
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    expect(await screen.findByText(/A workspace administrator or risk officer has to set them first/)).toBeInTheDocument();
    expect(api.requests.some((item) => item.path.endsWith("/suggestion"))).toBe(false);
    expect(screen.getByRole("button", { name: "Turn on the autopilot" })).toBeDisabled();
  });

  it("ends at waiting for a second person in an organisation, and starts nothing", async () => {
    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(suggestedPlan(), "PORTFOLIO_MANAGER"));
    expect(await screen.findByText("Waiting for a second person")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the strategy and its approval" })).toHaveAttribute("href", "/strategies/stg_g1");
    expect(screen.queryByRole("button", { name: /Start the/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Turn on the autopilot" })).not.toBeInTheDocument();
    expect(api.requests.filter((item) => item.method === "POST")).toHaveLength(0);
  });

  it("shows the tests running and a start that was cut off", async () => {
    const running = plan({ status: "TESTING", outcome: null, practice_candidate_id: null, plain_reason: "2 strategies are being tested with your amount." });
    running.candidates[1] = { ...running.candidates[1]!, status: "WAITING", checks: [] };
    const first = renderScreen(<GuidedStartScreen planId="gst_1" />, world(running));
    expect(await screen.findByText(/1 of 2 done/)).toBeInTheDocument();
    expect(screen.queryByText("Practice run")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Turn on the autopilot" })).not.toBeInTheDocument();
    first.unmount();
    renderScreen(<GuidedStartScreen planId="gst_1" />, world(plan({ status: "FAILED", outcome: null, practice_candidate_id: null, plain_reason: "The tests were cut off before they finished. Start the guided start again." })));
    expect(await screen.findByText(/The tests were cut off/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Start again with other numbers" })).toHaveAttribute("href", "/start");
  });

  it("needs a role that may trade, and an account when the role cannot make one", async () => {
    const first = renderScreen(<GuidedStartScreen planId={null} />, world(plan(), "COMPLIANCE_OFFICER"));
    expect(await screen.findByText("Your role can see bots but not start them.")).toBeInTheDocument();
    first.unmount();
    const none = world(plan(), "TRADER_OPERATOR");
    none.state.accounts = [];
    renderScreen(<GuidedStartScreen planId={null} />, none);
    expect(await screen.findByText(/your role cannot make one/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Test strategies for me" })).not.toBeInTheDocument();
  });

  it("needs no account first: it makes the paper account itself, once, and goes on", async () => {
    const user = userEvent.setup();
    const api = newcomer();
    api.state.accounts = [];
    api.state.guidedStarts = [];
    api.failNext("POST", "/v1/guided-start/plans", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<GuidedStartScreen planId={null} />, api);
    expect(await screen.findByText(/one named “My paper account” with simulated money is made for you/)).toBeInTheDocument();
    const go = screen.getByRole("button", { name: "Test strategies for me" });
    await user.click(go);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    const made = () => api.requests.filter((item) => item.method === "POST" && item.path === "/v1/accounts");
    expect(made()[0]!.body).toEqual({ name: "My paper account", kind: "PAPER", base_currency: "INR", starting_cash: inr("1000000") });
    // The account is kept, so trying again only asks for the tests.
    expect(await screen.findByText("It runs on your paper account “My paper account”.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Test strategies for me" }));
    await waitFor(() => expect(api.state.guidedStarts).toHaveLength(1));
    expect(made()).toHaveLength(1);
    expect(api.state.accounts).toHaveLength(1);
  });

  it("gives a first account as much simulated money as the person wants to use", async () => {
    const user = userEvent.setup();
    const api = newcomer();
    api.state.accounts = [];
    renderScreen(<GuidedStartScreen planId={null} />, api);
    const amount = await screen.findByLabelText("Amount the bot may use (INR)");
    await user.clear(amount);
    await user.type(amount, "25,00,000");
    await user.click(screen.getByRole("button", { name: "Test strategies for me" }));
    await waitFor(() => expect(api.requests.find((item) => item.method === "POST" && item.path === "/v1/accounts")!.body).toMatchObject({ starting_cash: inr("2500000") }));
  });

  it("uses a paper account the person already has when another one is on screen", async () => {
    const user = userEvent.setup();
    const api = newcomer();
    const paper = api.state.accounts.find((item) => item.account_id === IDS.paper)!;
    api.state.accounts = [{ ...paper, account_id: "acc_imported", name: "Old broker", kind: "IMPORTED", simulated: false }, paper];
    const first = renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await user.click(await screen.findByRole("button", { name: `Use ${paper.name}` }));
    expect(await screen.findByText("What the system decided")).toBeInTheDocument();
    first.unmount();
    renderScreen(<GuidedStartScreen planId={null} />, api);
    await user.click(await screen.findByRole("button", { name: "Test strategies for me" }));
    await waitFor(() => expect(api.requests.some((item) => item.method === "POST" && item.path === "/v1/guided-start/plans")).toBe(true));
    expect(api.requests.some((item) => item.method === "POST" && item.path === "/v1/accounts")).toBe(false);
  });

  it("offers to go on with a start that was left before its yes", async () => {
    const first = renderScreen(<GuidedStartScreen planId={null} />, world(suggestedPlan()));
    expect(await screen.findByRole("link", { name: "Continue" })).toHaveAttribute("href", "/start?plan=gst_1");
    first.unmount();
    renderScreen(<GuidedStartScreen planId={null} />, world(plan({ status: "FAILED", outcome: null })));
    await screen.findByRole("button", { name: "Test strategies for me" });
    expect(screen.queryByRole("link", { name: "Continue" })).not.toBeInTheDocument();
  });

  it("is counted as a screen by its name only", () => {
    expect(screenOf("/start")).toBe("STRATEGIES");
  });
});

describe("autopilot of a guided start (V3-01.10, V3-09.25)", () => {
  const agree = /I approve these rules as my own review/;
  const posts = (api: FakeApi) => api.requests.filter((item) => item.method === "POST");

  async function confirm(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByLabelText(agree));
    await user.click(screen.getByRole("button", { name: "Turn on the autopilot" }));
  }

  it("runs by itself after one confirmation: every version approved, one permission, one bot for each strategy", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(suggestedPlan()));
    const on = await screen.findByRole("button", { name: "Turn on the autopilot" });
    expect(on).toBeDisabled();
    const rules = within(screen.getByRole("list", { name: "Rules you approve", hidden: true })).getAllByRole("listitem", { hidden: true });
    expect(rules).toHaveLength(2);
    for (const rule of rules) expect(rule).toHaveTextContent(/buys when the fast average crosses above the slow one/);
    await confirm(user);
    await waitFor(() => expect(api.state.bots.filter((bot) => bot.state === "RUNNING")).toHaveLength(2));
    const steps = posts(api).map((item) => item.path.replace(/(mdt|bot)_[^/]+/, "$1"));
    expect(steps).toEqual([
      "/v1/strategy-versions/stv_g1/decision", "/v1/strategy-versions/stv_g2/decision", "/v1/mandates", "/v1/mandates/mdt/approve",
      "/v1/guided-start/plans/gst_1/autopilot", "/v1/bots", "/v1/bots/bot/start", "/v1/bots", "/v1/bots/bot/start",
    ]);
    expect(new Set(posts(api).map((item) => item.headers.get("idempotency-key"))).size).toBe(steps.length);
    expect(posts(api).find((item) => item.path.endsWith("/autopilot"))!.body).toEqual({ allow_practice: false });
    expect(api.state.mandates).toHaveLength(1);
    expect(api.state.mandates[0]).toMatchObject({
      status: "APPROVED",
      terms: { mode: "PAPER", max_capital: inr("10000"), max_loss: inr("500.00"), strategy_version_ids: ["stv_g1", "stv_g2"], instrument_ids: [IDS.instrument] },
    });
    for (const bot of api.state.bots) expect(bot).toMatchObject({ guided_start_id: "gst_1", mandate_id: api.state.mandates[0]!.mandate_id, parameters: { capital: inr("9523.80") } });
    // What was approved is recorded as what it is: the second did not pass its test.
    expect(api.state.strategies.map((item) => item.versions[0]!.review?.note)).toEqual(["Approved in the guided start.", expect.stringMatching(/only while they pass their test/)]);
    expect(await screen.findByText("It passes its test and may trade.", { selector: "[role=status] p" })).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Autopilot: Trend following on BTCINR" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Finish the setup" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Set up one bot/ })).not.toBeInTheDocument();
  });

  it("gives the permission and every bot all the coins a strategy trades together, and shows the share held at once (V3-09.07)", async () => {
    const user = userEvent.setup();
    const base = suggestedPlan();
    const coins = [IDS.instrument, "ins_0000000000000000000000000b"];
    const together: Schemas["GuidedStartPlan"] = {
      ...base,
      rules_version: "guided-start@4",
      limits: { ...base.limits, stop_loss_pct: "15", in_use_pct: "33.33" },
      candidates: base.candidates.map((item) => ({ ...item, symbol: "BTCINR, ETHINR", instrument_ids: coins })),
    };
    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(together));
    const held = (await screen.findByText("In holdings at once, at most")).closest("div")!;
    expect(held).toHaveTextContent(/33\.33\s?% of the amount/);
    await confirm(user);
    await waitFor(() => expect(api.state.bots.filter((bot) => bot.state === "RUNNING")).toHaveLength(2));
    expect(api.state.mandates[0]!.terms.instrument_ids).toEqual(coins);
    for (const bot of api.state.bots) expect(bot.instrument_ids).toEqual(coins);
    expect(await screen.findByRole("link", { name: "Autopilot: Trend following on BTCINR, ETHINR" })).toBeInTheDocument();
  });

  it("says before it is turned on that the account's limit on one order would refuse the bots' orders, and changes no limit (V3-11.03)", async () => {
    const base = suggestedPlan();
    const large: Schemas["GuidedStartPlan"] = { ...base, candidates: base.candidates.map((item, at) => ({ ...item, largest_order: inr(at === 0 ? "833.25" : "400.00") })) };
    const tight = world(large);
    tight.state.policies[IDS.paper]!.limits.max_order_notional = inr("100");
    const { api, unmount } = renderScreen(<GuidedStartScreen planId="gst_1" />, tight);
    const notice = (await screen.findByText(/A bot of this plan can ask for an order of about/)).closest("div")!;
    expect(notice).toHaveTextContent(/at most ₹\s?100(\.00)?\b/);
    expect(notice).toHaveTextContent(/about ₹\s?833\.25/);
    expect(within(notice).getByRole("link", { name: "Change limits on the Risk screen" })).toHaveAttribute("href", "/risk");
    expect(api.requests.filter((item) => item.method !== "GET")).toHaveLength(0);
    unmount();

    // A limit that fits every order of the plan, and a plan from before the figure existed, say nothing.
    const wide = world(large);
    wide.state.policies[IDS.paper]!.limits.max_order_notional = inr("833.25");
    const second = renderScreen(<GuidedStartScreen planId="gst_1" />, wide);
    await screen.findByRole("button", { name: "Turn on the autopilot" });
    expect(screen.queryByText(/A bot of this plan can ask for an order of about/)).not.toBeInTheDocument();
    second.unmount();
    const older = world(base);
    older.state.policies[IDS.paper]!.limits.max_order_notional = inr("100");
    renderScreen(<GuidedStartScreen planId="gst_1" />, older);
    await screen.findByRole("button", { name: "Turn on the autopilot" });
    expect(screen.queryByText(/A bot of this plan can ask for an order of about/)).not.toBeInTheDocument();
  });

  it("waits in cash when nothing passes, unless the person allows practice, which every bot then says", async () => {
    const user = userEvent.setup();
    const first = renderScreen(<GuidedStartScreen planId="gst_1" />, world(plan()));
    await confirm(user);
    expect(await screen.findByText("Waiting in cash")).toBeInTheDocument();
    expect(screen.queryByText("Practice")).not.toBeInTheDocument();
    first.unmount();

    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(plan()));
    await user.click(await screen.findByLabelText("Also trade while no strategy passes, as practice"));
    await confirm(user);
    expect(await screen.findByText("Practice")).toBeInTheDocument();
    expect(posts(api).find((item) => item.path.endsWith("/autopilot"))!.body).toEqual({ allow_practice: true });
    await waitFor(() => expect(api.state.bots).toHaveLength(2));
    for (const bot of api.state.bots) expect(bot.name).toMatch(/^Autopilot, practice allowed: /);
  });

  it("finishes a setup that was cut off, also on a new visit, and never starts a bot that was stopped", async () => {
    const user = userEvent.setup();
    const api = world(suggestedPlan());
    const original = api.handle.bind(api);
    let bots = 0;
    api.handle = async (request) =>
      request.method === "POST" && request.url.endsWith("/v1/bots") && ++bots === 2
        ? new Response(JSON.stringify({ type: "about:blank", title: "Unavailable", status: 503, code: "DEPENDENCY_UNAVAILABLE" }), { status: 503, headers: { "content-type": "application/problem+json" } })
        : original(request);
    const first = renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await confirm(user);
    expect(await screen.findByRole("button", { name: "Finish the setup" })).toBeInTheDocument();
    expect(await screen.findByText(/Steps already done are kept/)).toBeInTheDocument();
    expect(api.state.bots).toHaveLength(1);
    first.unmount();

    const stopped = api.state.bots[0]!;
    stopped.state = "STOPPED";
    stopped.state_reason = "Stopped by a person.";
    // More newer bots than one answer of the server holds do not hide the plan's own.
    api.state.bots = [...Array.from({ length: 230 }, (_, at) => ({ ...stopped, bot_id: `bot_other_${at}`, guided_start_id: null, mandate_id: "mdt_other" })), stopped];
    const own = () => api.state.bots.filter((bot) => bot.guided_start_id === "gst_1");
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await user.click(await screen.findByRole("button", { name: "Finish the setup" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Finish the setup" })).not.toBeInTheDocument());
    expect(own()).toHaveLength(2);
    expect(stopped.state).toBe("STOPPED");
    expect(own().find((bot) => bot !== stopped)!.state).toBe("RUNNING");
    expect(api.state.mandates).toHaveLength(1);
    expect(new Set(own().map((bot) => bot.mandate_id)).size).toBe(1);
  });

  it("takes the permission of an earlier visit that was cut off before the first bot", async () => {
    const user = userEvent.setup();
    const api = world(suggestedPlan());
    api.failNext("POST", "/v1/guided-start/plans/gst_1/autopilot", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    const first = renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await confirm(user);
    expect(await screen.findByText(/Steps already done are kept/)).toBeInTheDocument();
    first.unmount();
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await confirm(user);
    await waitFor(() => expect(api.state.bots.filter((bot) => bot.state === "RUNNING")).toHaveLength(2));
    expect(api.state.mandates).toHaveLength(1);
  });

  it("withdraws the permission again when no bot could be made", async () => {
    const user = userEvent.setup();
    const api = world(suggestedPlan());
    api.failNext("POST", "/v1/guided-start/plans/gst_1/autopilot", { status: 409, code: "CONFLICT" });
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await confirm(user);
    await waitFor(() => expect(api.state.mandates[0]?.status).toBe("REVOKED"));
    expect(api.state.bots).toHaveLength(0);
    await user.click(await screen.findByRole("button", { name: "Turn on the autopilot" }));
    await waitFor(() => expect(api.state.bots.filter((bot) => bot.state === "RUNNING")).toHaveLength(2));
    expect(api.state.mandates.filter((item) => item.status === "APPROVED")).toHaveLength(1);
  });

  it("shows what it decided by itself and why, an uncompleted check, and turns off for good on request", async () => {
    const user = userEvent.setup();
    const kept = suggestedPlan();
    const [trend, breakout] = kept.candidates;
    kept.autopilot = {
      status: "ON", allow_practice: false, selected_candidate_id: null, practice: false,
      plain: "No strategy passes its test now, so nothing is bought.",
      turned_on_at: T0, ends_at: "2027-01-23T09:15:00Z", valid_until: "2026-12-29T09:15:00Z",
      last_checked_at: "2026-12-26T09:15:00Z", last_tried_at: "2026-12-27T09:15:00Z", checks_made: 2,
      results: [
        { candidate_id: trend!.candidate_id, suitable: false, plain: "After costs it did not beat cash.", worst_fall_pct: "12.5", tested_to: "2026-12-26T00:00:00Z", simulated: true },
        { candidate_id: breakout!.candidate_id, suitable: null, plain: "The test could not be repeated: no prices.", simulated: true },
      ],
      changes: [
        { at: "2026-12-26T09:15:00Z", candidate_id: null, practice: false, plain: "The trend rules no longer pass.", simulated: true },
        { at: T0, candidate_id: trend!.candidate_id, practice: false, plain: "The trend rules may trade.", simulated: true },
      ],
      simulated: true,
    };
    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(kept));
    expect(await screen.findByText("Waiting in cash")).toBeInTheDocument();
    const check = screen.getByRole("region", { name: "The last daily check" });
    expect(check).toHaveTextContent("After costs it did not beat cash. Largest fall in the test: 12.5%.");
    expect(check).toHaveTextContent("Not known");
    expect(screen.getByText(/could not be completed\. It is tried again/)).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "What it changed" })).getAllByRole("listitem")[0]).toHaveTextContent("The trend rules no longer pass.");
    expect(screen.getByText(/likelier one passes by luck/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Turn off the autopilot" }));
    expect(posts(api)).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Turn it off for good" }));
    expect(await screen.findByText("It buys nothing more")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Turn off the autopilot" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Finish the setup" })).not.toBeInTheDocument();
  });
});
