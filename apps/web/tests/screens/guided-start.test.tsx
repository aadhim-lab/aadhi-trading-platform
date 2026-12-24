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

  it("runs the one that fell least as practice only when the person asks, and names the bot Practice", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(plan()));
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

  it.each([
    ["the rules in words", "/v1/strategy-versions/stv_g1"],
    ["the evidence", "/v1/strategies/stg_g1"],
    ["the risk limits", `/v1/risk/policies/${IDS.paper}`],
  ])("offers no confirmation until %s have loaded, and loads them again when asked", async (what, path) => {
    const user = userEvent.setup();
    const api = world(suggestedPlan());
    api.failNext("GET", path, { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    expect(await screen.findByText(`Could not load ${what}`)).toBeInTheDocument();
    expect(screen.getByText(/The bot cannot be started until this has loaded/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start the bot" })).not.toBeInTheDocument();
    expect(screen.queryByText("Evidence Card")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("button", { name: "Start the bot" })).toBeDisabled();
    expect(screen.getByText("Evidence Card")).toBeInTheDocument();
    expect(api.requests.filter((item) => item.method !== "GET")).toHaveLength(0);
  });

  it("starts the suggested bot after one confirmation, through the person's own approval and limits", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(suggestedPlan()));
    expect(await screen.findByText("One strategy suggested")).toBeInTheDocument();
    expect(screen.queryByText("Practice run")).not.toBeInTheDocument();
    expect(await within(await screen.findByRole("region", { name: "The rules in words" })).findByText(/buys when the fast average crosses above the slow one/)).toBeInTheDocument();
    expect(screen.getByText(/as your own review, not an independent one/)).toBeInTheDocument();
    await user.click(screen.getByLabelText(/I have read the rules and the evidence/));
    await user.click(screen.getByRole("button", { name: "Start the bot" }));
    await waitFor(() => expect(api.state.bots[0]?.state).toBe("RUNNING"));
    const steps = api.requests.filter((item) => item.method === "POST").map((item) => item.path.replace(/(mdt|bot)_[^/]+/, "$1"));
    expect(steps).toEqual(["/v1/strategy-versions/stv_g1/decision", "/v1/mandates", "/v1/mandates/mdt/approve", "/v1/bots", "/v1/guided-start/plans/gst_1/watch", "/v1/bots/bot/start"]);
    expect(api.state.guidedStarts[0]!.watch).toMatchObject({ bot_id: api.state.bots[0]!.bot_id, candidate_id: api.state.guidedStarts[0]!.suggested_candidate_id, status: "WATCHING" });
    const keys = api.requests.filter((item) => item.method === "POST").map((item) => item.headers.get("idempotency-key"));
    expect(new Set(keys).size).toBe(6);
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

  it("says when the daily check could not be set up, and sets it up when asked again", async () => {
    const user = userEvent.setup();
    const api = world(suggestedPlan());
    api.failNext("POST", "/v1/guided-start/plans/gst_1/watch", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await user.click(await screen.findByLabelText(/I have read the rules and the evidence/));
    await user.click(screen.getByRole("button", { name: "Start the bot" }));
    expect(await screen.findByText(/The bot is running inside its limits. Its daily check could not be set up/)).toBeInTheDocument();
    expect(api.state.bots[0]!.state).toBe("RUNNING");
    expect(api.state.guidedStarts[0]!.watch ?? null).toBeNull();
    await user.click(screen.getByRole("button", { name: "Set up the daily check" }));
    await waitFor(() => expect(api.state.guidedStarts[0]!.watch?.status).toBe("WATCHING"));
    expect(api.state.bots).toHaveLength(1);
    expect(api.state.mandates).toHaveLength(1);
  });

  it("shows the daily check of the bot and offers no second bot from the same plan", async () => {
    const kept = suggestedPlan();
    kept.watch = {
      bot_id: "bot_w1", candidate_id: kept.suggested_candidate_id!, strategy_version_id: "stv_g1", spec_hash: HASH, practice: false, status: "REASONS_ENDED",
      reason_code: "NO_LONGER_PASSES_GATE", plain: "The same test on newer prices no longer passes the research check. The bot is being stopped.",
      started_at: T0, last_checked_at: "2026-12-26T09:15:00Z", last_check: "ENDED", ended_at: "2026-12-26T09:15:00Z", simulated: true,
    };
    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(kept));
    const check = await screen.findByRole("status", { name: "Daily check" });
    expect(within(check).getByText(/no longer passes the research check/)).toBeInTheDocument();
    expect(within(check).getByText(/Last check on .*: the test no longer passes\./)).toBeInTheDocument();
    expect(within(check).getByRole("link", { name: "Open the bot" })).toHaveAttribute("href", "/bots/bot_w1");
    expect(screen.getByText("Reasons ended")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start the bot" })).not.toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(api.requests.filter((item) => item.method !== "GET")).toHaveLength(0);
  });

  it("says when the bot was created but could not be started", async () => {
    const user = userEvent.setup();
    const api = world(suggestedPlan());
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    await user.click(await screen.findByLabelText(/I have read the rules and the evidence/));
    api.state.bots = [];
    const original = api.handle.bind(api);
    api.handle = async (request) => (request.url.endsWith("/start") ? new Response(JSON.stringify({ type: "about:blank", title: "Conflict", status: 409, code: "CONFLICT", detail: "Trading is halted." }), { status: 409, headers: { "content-type": "application/problem+json" } }) : original(request));
    await user.click(screen.getByRole("button", { name: "Start the bot" }));
    expect(await screen.findByText(/it could not be started/)).toBeInTheDocument();
    for (const link of screen.getAllByRole("link", { name: "Open the bot" })) expect(link).toHaveAttribute("href", `/bots/${api.state.bots[0]!.bot_id}`);
    expect(api.state.bots[0]!.state).toBe("STOPPED");
  });

  it("leads to the Risk screen when the account has no limits and sets none itself", async () => {
    const api = world(suggestedPlan());
    api.state.policies = {};
    renderScreen(<GuidedStartScreen planId="gst_1" />, api);
    expect(await screen.findByText(/No risk limits are set for this account/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Set limits on the Risk screen" })).toHaveAttribute("href", "/risk");
    await userEvent.setup().click(screen.getByLabelText(/I have read the rules and the evidence/));
    expect(screen.getByRole("button", { name: "Start the bot" })).toBeDisabled();
    expect(api.requests.filter((item) => item.method !== "GET")).toHaveLength(0);
  });

  it("ends at waiting for a second person in an organisation, and starts nothing", async () => {
    const { api } = renderScreen(<GuidedStartScreen planId="gst_1" />, world(suggestedPlan(), "PORTFOLIO_MANAGER"));
    expect(await screen.findByText("Waiting for a second person")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the strategy and its approval" })).toHaveAttribute("href", "/strategies/stg_g1");
    expect(screen.queryByRole("button", { name: /Start the/ })).not.toBeInTheDocument();
    expect(api.requests.filter((item) => item.method === "POST")).toHaveLength(0);
  });

  it("shows the tests running and a start that was cut off", async () => {
    const running = plan({ status: "TESTING", outcome: null, practice_candidate_id: null, plain_reason: "2 strategies are being tested with your amount." });
    running.candidates[1] = { ...running.candidates[1]!, status: "WAITING", checks: [] };
    const first = renderScreen(<GuidedStartScreen planId="gst_1" />, world(running));
    expect(await screen.findByText(/1 of 2 done/)).toBeInTheDocument();
    expect(screen.queryByText("Practice run")).not.toBeInTheDocument();
    first.unmount();
    renderScreen(<GuidedStartScreen planId="gst_1" />, world(plan({ status: "FAILED", outcome: null, practice_candidate_id: null, plain_reason: "The tests were cut off before they finished. Start the guided start again." })));
    expect(await screen.findByText(/The tests were cut off/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Start again with other numbers" })).toHaveAttribute("href", "/start");
  });

  it("needs a paper account, and a role that may trade", async () => {
    const api = world(plan(), "COMPLIANCE_OFFICER");
    const first = renderScreen(<GuidedStartScreen planId={null} />, api);
    expect(await screen.findByText("Your role can see bots but not start them.")).toBeInTheDocument();
    first.unmount();
    const none = world(plan());
    none.state.accounts = [];
    renderScreen(<GuidedStartScreen planId={null} />, none);
    expect(await screen.findByRole("link", { name: "Go to Accounts" })).toBeInTheDocument();
  });

  it("is counted as a screen by its name only", () => {
    expect(screenOf("/start")).toBe("STRATEGIES");
  });
});
