import type { Schemas } from "@aadhi/contracts";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { BacktestScreen } from "@/features/backtest";
import { StrategiesScreen, StrategyScreen } from "@/features/strategies";
import { NewStrategyScreen } from "@/features/strategy-builder";
import { formatPercent } from "@/lib/format";
import { parameterError, readableSummary, writePath } from "@/lib/spec";
import { IDS, createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const spec = {
  kind: "TREND_FOLLOWING",
  interval: "1d",
  params: { indicators: { fast: { type: "EMA", period: 20 } }, allocation_pct: "100" },
  risk: { stop_loss_pct: "8" },
  tunable: { "params.indicators.fast.period": [10, 20] },
};
const template: Schemas["StrategyTemplate"] = {
  template_id: "trend",
  kind: "TREND_FOLLOWING",
  title: "Trend following",
  description: "Buy when a fast average crosses a slow one.",
  spec,
  parameters: [
    { path: "params.indicators.fast.period", label: "Fast average, bars", value_type: "INTEGER", minimum: "2", maximum: "500" },
    { path: "params.allocation_pct", label: "Share of the account to use", value_type: "PERCENT", minimum: "1", maximum: "100" },
    { path: "risk.stop_loss_pct", label: "Stop loss", value_type: "PERCENT", minimum: "0.1", maximum: "50" },
    { path: "interval", label: "Candle size", value_type: "CHOICE", choices: ["1h", "1d"] },
  ],
  risks: ["Loses in sideways markets."],
};
const rebalancing: Schemas["StrategyTemplate"] = {
  template_id: "weights",
  kind: "REBALANCING",
  title: "Portfolio rebalancing",
  description: "Hold fixed shares.",
  spec: { kind: "REBALANCING", interval: "1d", params: { weights: { ins_00000000000000000000000000: "50" } } },
  parameters: [{ path: "params.weights", label: "Weights", value_type: "PERCENT" }],
  risks: ["It sells what has risen."],
};
const grid: Schemas["StrategyTemplate"] = {
  template_id: "grid",
  kind: "GRID",
  title: "Grid",
  description: "Buy a step lower, sell a step higher.",
  spec: { kind: "GRID", interval: "1d", params: { lower: "100", upper: "120", levels: 5, order_amount: "10000" } },
  parameters: [
    { path: "params.lower", label: "Lowest price", value_type: "DECIMAL" },
    { path: "params.upper", label: "Highest price", value_type: "DECIMAL" },
    { path: "params.levels", label: "Levels", value_type: "INTEGER", minimum: "2", maximum: "200" },
    { path: "params.order_amount", label: "Money at each level", value_type: "AMOUNT" },
  ],
  risks: ["A price that leaves the range leaves the grid holding what it bought."],
};
const version: Schemas["StrategyVersion"] = {
  strategy_version_id: "stv_1",
  strategy_id: "stg_1",
  version: 1,
  spec,
  spec_hash: "b".repeat(64),
  sdk_version: "1",
  created_by: IDS.user,
  created_at: "2026-12-24T09:15:00Z",
};
const strategy: Schemas["Strategy"] = {
  strategy_id: "stg_1",
  tenant_id: IDS.tenant,
  name: "Trend one",
  kind: "TREND_FOLLOWING",
  status: "DRAFT",
  created_by: IDS.user,
  created_at: "2026-12-24T09:15:00Z",
  draft_spec: spec,
  summary: "A test may choose values for: params.indicators.fast.period. Long only.",
  versions: [version],
};
const money = (amount: string) => ({ amount, currency: "INR" });
const costs: Schemas["CostModel"] = {
  version: "in-equity-delivery-v1",
  title: "Indian equity, delivery",
  currency: "INR",
  asset_classes: ["EQUITY"],
  components: [],
  assumptions: ["Orders fill at the next open."],
  model_hash: "c".repeat(64),
};
const metrics = (net: string, returned: string): Schemas["BacktestMetrics"] => ({
  net_pnl: money(net),
  gross_pnl: money("120.10"),
  total_costs: money("150.05"),
  return_pct: returned,
  return_low_pct: "-9.5000",
  return_high_pct: "8.2500",
  benchmark_return_pct: "3.0000",
  max_drawdown_pct: "4.5000",
  trades: 8,
});
const finished: Schemas["Backtest"] = {
  backtest_id: "bkt_1",
  status: "SUCCEEDED",
  strategy_id: "stg_1",
  attempts_before_this: 3,
  request: {
    strategy_version_id: "stv_1",
    instrument_ids: [IDS.instrument],
    from: "2024-12-24T00:00:00Z",
    to: "2026-12-24T00:00:00Z",
    initial_capital: money("100000"),
    cost_model_version: costs.version,
    mode: "WALK_FORWARD",
    walk_forward_folds: 4,
    seed: 0,
  },
  in_sample: metrics("5000.00", "5.0000"),
  out_of_sample: metrics("-29.95", "-0.0299"),
  assessment: {
    verdict: "LIKELY_OVERFIT",
    reasons: ["LIKELY_OVERFIT"],
    plain_reason: "It did far worse on data it was not tuned on. A backtest is a research estimate in simulation, not a forecast of profit.",
    judged_on: "OUT_OF_SAMPLE",
    beats_cash: false,
    beats_benchmark: false,
    gate_version: "1",
  },
  data_source: "SYNTHETIC",
  created_at: "2026-12-24T09:15:00Z",
  simulated: true,
};

function api(change: (state: FakeApi["state"]) => void = () => undefined): FakeApi {
  const fake = createFakeApi();
  fake.state.templates = [template, rebalancing];
  fake.state.costModels = [costs, { ...costs, version: "in-crypto-spot-v1", title: "Crypto spot", asset_classes: ["CRYPTO_SPOT"] }];
  fake.state.strategies = [structuredClone(strategy)];
  fake.state.curves.bkt_1 = {
    backtest_id: "bkt_1",
    currency: "INR",
    segment: "OUT_OF_SAMPLE",
    points: [
      { at: "2025-05-16T03:45:00Z", equity: "100000.00", benchmark_equity: "100000.00" },
      { at: "2025-05-17T03:45:00Z", equity: "99970.05", benchmark_equity: "103000.00" },
    ],
    fills: [],
    simulated: true,
  };
  change(fake.state);
  return fake;
}
const posts = (fake: FakeApi, path: string) => fake.requests.filter((item) => item.method === "POST" && item.path === path);

async function sayWhatItIsFor(user: ReturnType<typeof userEvent.setup>) {
  await user.selectOptions(screen.getByLabelText("Market"), "SHARES");
  await user.type(screen.getByLabelText("Most money to use (INR)"), "1,00,000");
  await user.type(screen.getByLabelText("Largest loss to allow (INR)"), "5000");
}
const GOAL = { market: "SHARES", objective: "FOLLOW_RISES", capital: { amount: "100000", currency: "INR" }, max_loss: { amount: "5000", currency: "INR" } } as const;

describe("changing the rules of a strategy (V3-08.01)", () => {
  const rsi = (extra: object) => ({ kind: "MEAN_REVERSION", interval: "1d", params: { indicators: { rsi: { type: "RSI", period: 14 }, ...extra } } });
  const period = (name: string, label: string) => ({ path: `params.indicators.${name}.period`, label, value_type: "INTEGER" as const, minimum: "2", maximum: "500" });
  const bounce: Schemas["StrategyTemplate"] = { ...template, template_id: "bounce", kind: "MEAN_REVERSION", spec: rsi({}), parameters: [period("rsi", "RSI period, bars")] };
  const pullback: Schemas["StrategyTemplate"] = { ...bounce, template_id: "pullback", spec: rsi({ average: { type: "SMA", period: 50 } }), parameters: [period("rsi", "RSI period, bars"), period("average", "Average, bars")] };
  const put: Schemas["StrategyTemplate"] = { ...bounce, template_id: "put", spec: { ...rsi({}), contracts: { kind: "PUT", min_days: 20 } }, parameters: [period("rsi", "RSI period, bars"), { path: "contracts.min_days", label: "Days left", value_type: "INTEGER", minimum: "2", maximum: "60" }] };

  async function change(own: object) {
    const user = userEvent.setup();
    const fake = api((state) => {
      state.templates = [template, bounce, pullback, put];
      state.strategies = [{ ...structuredClone(strategy), kind: "MEAN_REVERSION", draft_spec: own as Record<string, unknown> }];
    });
    renderScreen(<StrategyScreen strategyId="stg_1" />, fake);
    await user.click(await screen.findByRole("button", { name: "Change" }));
    await screen.findByLabelText("RSI period, bars");
  }

  it("offers the values of the template the rules came from, when several are of one kind", async () => {
    await change(rsi({ average: { type: "SMA", period: 40 } }));
    expect(screen.getByLabelText("Average, bars")).toHaveValue("40");
  });

  it("offers the values of the contract to rules that buy a future or option, and to no others (V3-02.04)", async () => {
    await change({ ...rsi({}), contracts: { kind: "PUT", min_days: 30 } });
    expect(screen.getByLabelText("Days left")).toHaveValue("30");
  });

  it("offers no values of a contract to rules that buy the instrument itself", async () => {
    await change(rsi({}));
    expect(screen.queryByLabelText("Days left")).not.toBeInTheDocument();
  });

  it("offers the first template's values for rules that are like none of them", async () => {
    await change(rsi({ other: { type: "EMA", period: 9 } }));
    expect(screen.queryByLabelText("Average, bars")).not.toBeInTheDocument();
  });
});

describe("building a strategy (V3-08.01, V3-13.05)", () => {
  it("shows when a template loses money before anyone starts", async () => {
    renderScreen(<NewStrategyScreen />, api());
    expect(await screen.findByText("Loses in sideways markets.")).toBeInTheDocument();
  });

  it("checks the rules on the server, reads them back, then saves and freezes version 1", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(<NewStrategyScreen />, api());
    await user.click(await screen.findByRole("button", { name: "Use this: Trend following" }));
    await user.type(screen.getByLabelText("Name"), "My trend");
    await sayWhatItIsFor(user);
    const fast = screen.getByLabelText("Fast average, bars");
    await user.clear(fast);
    await user.type(fast, "1");
    expect(screen.getByText("At least 2.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Check the rules" })).toBeDisabled();
    await user.type(fast, "5");
    await user.clear(screen.getByLabelText("Stop loss (%)"));
    expect(screen.queryByRole("button", { name: "Save strategy" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Check the rules" }));
    expect(await screen.findByText("This is how the rules read")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save strategy" }));
    await waitFor(() => expect(fake.requests.some((item) => item.method === "POST" && item.path.endsWith("/versions"))).toBe(true));
    const sent = posts(fake, "/v1/strategies")[0]!.body as { name: string; spec: typeof spec & { goal: unknown } };
    expect(sent.spec.goal).toEqual(GOAL);
    expect(sent.name).toBe("My trend");
    // A count is a JSON integer, a percentage stays decimal text, an emptied optional value is left out.
    expect(sent.spec.params).toEqual({ indicators: { fast: { type: "EMA", period: 15 } }, allocation_pct: "100" });
    expect(sent.spec.risk).toEqual({});
  });

  it("asks for a new check after any change", async () => {
    const user = userEvent.setup();
    renderScreen(<NewStrategyScreen />, api());
    await user.click(await screen.findByRole("button", { name: "Use this: Trend following" }));
    await sayWhatItIsFor(user);
    await user.click(screen.getByRole("button", { name: "Check the rules" }));
    await screen.findByRole("button", { name: "Save strategy" });
    await user.type(screen.getByLabelText("Fast average, bars"), "1");
    expect(screen.queryByRole("button", { name: "Save strategy" })).not.toBeInTheDocument();
  });

  it("says which words it left out, and does not offer to save rules that were not understood", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(
      <NewStrategyScreen />,
      api((state) => {
        state.preview = {
          valid: false,
          not_understood: ["follow the news"],
          issues: [{ path: "natural_language", code: "nothing_understood", message: "Nothing says when to buy." }],
        };
      }),
    );
    await user.click(await screen.findByRole("button", { name: "Describe the rules" }));
    await user.type(screen.getByLabelText("The rules"), "follow the news");
    await user.click(screen.getByRole("button", { name: "Check the rules" }));
    const answer = within(await screen.findByRole("status"));
    expect(answer.getByText("follow the news")).toBeInTheDocument();
    expect(answer.getByText("Nothing says when to buy.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save strategy" })).not.toBeInTheDocument();
    expect(posts(fake, "/v1/strategies")).toHaveLength(0);
  });

  it("starts the goal from what the template says it is for, where that is not what its kind usually is for (V3-02.04)", async () => {
    const user = userEvent.setup();
    renderScreen(
      <NewStrategyScreen />,
      api((state) => {
        state.templates = [template, { ...template, template_id: "put", title: "Buy a put", objective: "KEEP_A_MIX" }];
      }),
    );
    await user.click(await screen.findByRole("button", { name: "Use this: Buy a put" }));
    expect(screen.getByLabelText("What it should do")).toHaveValue("KEEP_A_MIX");
  });

  it("does not check a template before it is said what the strategy is for", async () => {
    const user = userEvent.setup();
    renderScreen(<NewStrategyScreen />, api());
    await user.click(await screen.findByRole("button", { name: "Use this: Trend following" }));
    // The objective starts at the one this kind of rules serves; the rest is the person's to say.
    expect(screen.getByLabelText("What it should do")).toHaveValue("FOLLOW_RISES");
    expect(screen.getByRole("button", { name: "Check the rules" })).toBeDisabled();
    await sayWhatItIsFor(user);
    expect(screen.getByRole("button", { name: "Check the rules" })).toBeEnabled();
    await user.type(screen.getByLabelText("Largest loss to allow (INR)"), "00");
    expect(screen.getByText("Not more than the money it may use.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Check the rules" })).toBeDisabled();
  });

  it("does not save before the service has seen money typed ahead of the market", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(
      <NewStrategyScreen />,
      api((state) => {
        state.preview = { goal: { market: "SHARES", objective: "FOLLOW_RISES" } };
      }),
    );
    await user.click(await screen.findByRole("button", { name: "Describe the rules" }));
    await user.type(screen.getByLabelText("Name"), "Shares");
    await user.type(screen.getByLabelText("The rules"), "buy indian shares");
    await user.type(screen.getByLabelText("Most money to use"), "9000");
    await user.type(screen.getByLabelText("Largest loss to allow"), "500");
    await user.click(screen.getByRole("button", { name: "Check the rules" }));
    // The money had no currency yet, so it was not sent and would be lost by saving now.
    expect(await screen.findByText(/Fill in what it is for/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save strategy" })).not.toBeInTheDocument();
    fake.state.preview = { goal: { market: "SHARES", objective: "FOLLOW_RISES", capital: { amount: "9000", currency: "INR" }, max_loss: { amount: "500", currency: "INR" } } };
    await user.click(screen.getByRole("button", { name: "Check the rules" }));
    expect(await screen.findByRole("button", { name: "Save strategy" })).toBeEnabled();
    const sent = posts(fake, "/v1/strategies/preview")[1]!.body as { goal: unknown };
    expect(sent.goal).toEqual({ capital: { amount: "9000", currency: "INR" }, max_loss: { amount: "500", currency: "INR" } });
  });

  it("sends the money anew when another currency is chosen for it", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(
      <NewStrategyScreen />,
      api((state) => {
        state.preview = { goal: { market: "CRYPTO", objective: "FOLLOW_RISES", capital: { amount: "500", currency: "INR" }, max_loss: { amount: "50", currency: "INR" } } };
      }),
    );
    await user.click(await screen.findByRole("button", { name: "Describe the rules" }));
    await user.type(screen.getByLabelText("The rules"), "crypto, budget 500, lose at most 50");
    await user.click(screen.getByRole("button", { name: "Check the rules" }));
    await user.selectOptions(await screen.findByLabelText("Currency"), "USDT");
    await user.click(screen.getByRole("button", { name: "Check the rules" }));
    const sent = posts(fake, "/v1/strategies/preview")[1]!.body as { goal: unknown };
    expect(sent.goal).toEqual({ capital: { amount: "500", currency: "USDT" }, max_loss: { amount: "50", currency: "USDT" } });
  });

  it("reads the goal from the text, asks for what is missing and shows what to look at", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(
      <NewStrategyScreen />,
      api((state) => {
        state.preview = { goal: { market: "CRYPTO", objective: "FOLLOW_RISES", capital: { amount: "500", currency: "USDT" } }, cautions: ["Nothing in these rules sells a holding."] };
      }),
    );
    await user.click(await screen.findByRole("button", { name: "Describe the rules" }));
    await user.type(screen.getByLabelText("Name"), "Coins");
    await user.type(screen.getByLabelText("The rules"), "buy bitcoin when it rises with a budget of 500 usdt");
    await user.click(screen.getByRole("button", { name: "Check the rules" }));
    expect(await screen.findByText("Nothing in these rules sells a holding.")).toBeInTheDocument();
    expect(screen.getByLabelText("Market")).toHaveValue("CRYPTO");
    expect(screen.getByLabelText("Most money to use (USDT)")).toHaveValue("500");
    expect(screen.queryByRole("button", { name: "Save strategy" })).not.toBeInTheDocument();
    expect(screen.getByText(/Fill in what it is for/)).toBeInTheDocument();
    fake.state.preview = { goal: { market: "CRYPTO", objective: "FOLLOW_RISES", capital: { amount: "500", currency: "USDT" }, max_loss: { amount: "50", currency: "USDT" } } };
    await user.type(screen.getByLabelText("Largest loss to allow (USDT)"), "50");
    await user.click(screen.getByRole("button", { name: "Check the rules" }));
    expect(await screen.findByRole("button", { name: "Save strategy" })).toBeEnabled();
    // Only what was typed is sent: the text still speaks for the rest.
    const sent = posts(fake, "/v1/strategies/preview")[1]!.body as { goal: unknown };
    expect(sent.goal).toEqual({ max_loss: { amount: "50", currency: "USDT" } });
  });

  it("starts a test with the money and the market the strategy is written for", async () => {
    renderScreen(
      <StrategyScreen strategyId="stg_1" />,
      api((state) => {
        state.strategies[0]!.versions[0]!.spec = { ...spec, goal: { ...GOAL, market: "CRYPTO", capital: { amount: "7000", currency: "INR" } } };
      }),
    );
    expect(await screen.findByLabelText(/Starting money/)).toHaveValue("7000");
    await waitFor(() => expect(within(screen.getByRole("list", { name: "Matching instruments" })).queryByText("RELIANCE")).not.toBeInTheDocument());
  });

  it("fills a grid's values from the service's suggestion, with its sentence that it is no forecast", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(<NewStrategyScreen />, api((state) => void state.templates.push(grid)));
    await user.click(await screen.findByRole("button", { name: "Use this: Grid" }));
    await sayWhatItIsFor(user);
    expect(screen.getByRole("button", { name: "Suggest a range" })).toBeDisabled();
    const list = screen.getByRole("list", { name: "Matching instruments" });
    await user.click((await within(list).findAllByRole("button"))[0]!);
    expect(screen.getByLabelText("Money for the whole grid")).toHaveValue("1,00,000");
    await user.click(screen.getByRole("button", { name: "Suggest a range" }));
    expect(await screen.findByText(/2400.00 to 3000.00 INR, 13 levels, 8333.33 INR at each level/)).toBeInTheDocument();
    expect(screen.getByText("It describes the past and is not a forecast.")).toBeInTheDocument();
    expect(screen.getByText(/Fees and taxes come on top, so give a bot that runs this grid a little more than 100000 INR/)).toBeInTheDocument();
    const asked = fake.requests.find((item) => item.path === "/v1/grid-suggestion")!;
    expect(Object.fromEntries(asked.query)).toEqual({ instrument_id: IDS.instrument, interval: "1d", amount: "100000" });
    // Nothing is filled in until the author says so.
    expect(screen.getByLabelText("Lowest price")).toHaveValue("100");
    await user.click(screen.getByRole("button", { name: "Use these values" }));
    expect(screen.getByLabelText("Lowest price")).toHaveValue("2400.00");
    expect(screen.getByLabelText("Highest price")).toHaveValue("3000.00");
    expect(screen.getByLabelText("Levels")).toHaveValue("13");
    expect(screen.getByLabelText("Money at each level")).toHaveValue("8333.33");
    // The fake offers no aim of its own for a grid, so one is chosen by hand.
    await user.selectOptions(screen.getByLabelText("What it should do"), "FOLLOW_RISES");
    await user.click(screen.getByRole("button", { name: "Check the rules" }));
    await screen.findByText("This is how the rules read");
    const sent = posts(fake, "/v1/strategies/preview")[0]!.body as { spec: { params: unknown } };
    expect(sent.spec.params).toEqual({ lower: "2400.00", upper: "3000.00", levels: 13, order_amount: "8333.33" });
  });

  it("says why no range is suggested, keeps the form as it was and shows the provider's notice", async () => {
    const user = userEvent.setup();
    const none = { suggested: false, grid: null, reason: "RANGE_TOO_NARROW", message: "Even two levels do not leave it.", sharing_notice: "Contains figures derived from CoinDCX prices. Not for sharing." } as const;
    renderScreen(<NewStrategyScreen />, api((state) => void (state.templates.push(grid), (state.gridSuggestion = none))));
    await user.click(await screen.findByRole("button", { name: "Use this: Grid" }));
    await sayWhatItIsFor(user);
    await user.click((await within(screen.getByRole("list", { name: "Matching instruments" })).findAllByRole("button"))[0]!);
    await user.click(screen.getByRole("button", { name: "Suggest a range" }));
    expect(await screen.findByText("No range is suggested. Even two levels do not leave it.")).toBeInTheDocument();
    expect(screen.getByText("Contains figures derived from CoinDCX prices. Not for sharing.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Use these values" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Lowest price")).toHaveValue("100");
  });

  it("drops a suggestion once the money of the goal is no longer the money it was worked out for", async () => {
    const user = userEvent.setup();
    renderScreen(<NewStrategyScreen />, api((state) => void state.templates.push(grid)));
    await user.click(await screen.findByRole("button", { name: "Use this: Grid" }));
    await sayWhatItIsFor(user);
    await user.click((await within(screen.getByRole("list", { name: "Matching instruments" })).findAllByRole("button"))[0]!);
    await user.click(screen.getByRole("button", { name: "Suggest a range" }));
    await screen.findByRole("button", { name: "Use these values" });
    const capital = screen.getByLabelText("Most money to use (INR)");
    await user.clear(capital);
    await user.type(capital, "200000");
    expect(screen.getByLabelText("Money for the whole grid")).toHaveValue("200000");
    expect(screen.queryByRole("button", { name: "Use these values" })).not.toBeInTheDocument();
    expect(screen.queryByText(/13 levels/)).not.toBeInTheDocument();
    expect(screen.queryByText(/a little more than/)).not.toBeInTheDocument();
  });

  it("starts the suggestion again when the market of the goal changes, so no coin's range goes into rules for shares", async () => {
    const user = userEvent.setup();
    renderScreen(<NewStrategyScreen />, api((state) => void state.templates.push(grid)));
    await user.click(await screen.findByRole("button", { name: "Use this: Grid" }));
    await sayWhatItIsFor(user);
    await user.click((await within(screen.getByRole("list", { name: "Matching instruments" })).findAllByRole("button"))[0]!);
    await user.click(screen.getByRole("button", { name: "Suggest a range" }));
    await screen.findByRole("button", { name: "Use these values" });
    await user.selectOptions(screen.getByLabelText("Market"), "CRYPTO");
    expect(screen.queryByRole("button", { name: "Use these values" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Instrument")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Suggest a range" })).toBeDisabled();
  });

  it("offers no suggestion to a template that is not a grid", async () => {
    const user = userEvent.setup();
    renderScreen(<NewStrategyScreen />, api());
    await user.click(await screen.findByRole("button", { name: "Use this: Trend following" }));
    expect(screen.queryByRole("button", { name: "Suggest a range" })).not.toBeInTheDocument();
  });

  it("never sends a template's placeholder instruments", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(<NewStrategyScreen />, api());
    await user.click(await screen.findByRole("button", { name: "Use this: Portfolio rebalancing" }));
    await sayWhatItIsFor(user);
    expect(screen.getByRole("button", { name: "Check the rules" })).toBeDisabled();
    const list = screen.getByRole("list", { name: "Matching instruments" });
    await user.click((await within(list).findAllByRole("button"))[0]!);
    await user.type(screen.getByLabelText("Share (%)"), "60.5");
    await user.click(screen.getByRole("button", { name: "Check the rules" }));
    await screen.findByText("This is how the rules read");
    const sent = posts(fake, "/v1/strategies/preview")[0]!.body as { spec: { params: { weights: Record<string, string> } } };
    expect(Object.values(sent.spec.params.weights)).toEqual(["60.5"]);
    expect(Object.keys(sent.spec.params.weights)[0]).not.toContain("0000000000000");
  });
});

describe("a strategy and its tests (V3-13.06)", () => {
  it("hides building from someone who may only read", async () => {
    renderScreen(<StrategiesScreen />, api((state) => void (state.me.membership.roles = ["RISK_OFFICER"])));
    expect((await screen.findAllByRole("link", { name: "Trend one" })).length).toBeGreaterThan(0);
    expect(screen.queryByRole("link", { name: "New strategy" })).not.toBeInTheDocument();
  });

  it("starts a walk-forward test with exact money and a cost model that fits the instrument", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(<StrategyScreen strategyId="stg_1" />, api());
    expect(await screen.findByText(/choose values for: fast period\. Long only/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run the test" })).toBeDisabled();
    await user.type(screen.getByLabelText("Instrument"), "RELIANCE");
    await user.click(await screen.findByRole("button", { name: /RELIANCE/ }));
    const model = await screen.findByLabelText("Costs to assume");
    expect(within(model).getAllByRole("option")).toHaveLength(1);
    const capital = screen.getByLabelText(/Starting money/);
    await user.clear(capital);
    await user.type(capital, "2,50,000.50");
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2024-01-01" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-01-01" } });
    await user.click(screen.getByRole("button", { name: "Run the test" }));
    await waitFor(() => expect(posts(fake, "/v1/backtests")).toHaveLength(1));
    expect(posts(fake, "/v1/backtests")[0]!.body).toEqual({
      strategy_version_id: "stv_1",
      instrument_ids: [IDS.instrument],
      from: "2024-01-01T00:00:00Z",
      to: "2026-01-01T00:00:00Z",
      initial_capital: { amount: "250000.50", currency: "INR" },
      cost_model_version: "in-equity-delivery-v1",
      mode: "WALK_FORWARD",
      walk_forward_folds: 4,
      seed: 0,
    });
  });

  it("asks before suspending", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(<StrategyScreen strategyId="stg_1" />, api());
    await user.click(await screen.findByRole("button", { name: "Suspend" }));
    expect(posts(fake, "/v1/strategies/stg_1/suspend")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Suspend strategy" }));
    expect(await screen.findByText("Suspended")).toBeInTheDocument();
  });
});

describe("reading a backtest (V3-08.05)", () => {
  it("leads with the verdict, puts unseen data first, and counts earlier attempts", async () => {
    renderScreen(<BacktestScreen backtestId="bkt_1" />, api((state) => void (state.backtests = [finished])));
    expect(await screen.findByText("Probably fitted to the past")).toBeInTheDocument();
    expect(screen.getByText(/not a forecast of profit/)).toBeInTheDocument();
    expect(screen.getByText(/tested 3 times before/)).toBeInTheDocument();
    expect(screen.getAllByText("Simulated").length).toBeGreaterThan(0);
    expect(screen.getByText(/says nothing about a real market/)).toBeInTheDocument();
    const net = within(screen.getByRole("table", { name: "Results" })).getByRole("row", { name: /Profit or loss after costs/ });
    const cells = within(net).getAllByRole("cell");
    expect(cells[0]).toHaveTextContent("−₹29.95");
    expect(cells[1]).toHaveTextContent("₹5,000.00");
    expect(screen.getByText("−9.5% to 8.25%", { selector: "td:nth-child(2)" })).toBeInTheDocument();
    const chart = await screen.findByRole("img", { name: /against buy and hold/ });
    fireEvent.keyDown(chart, { key: "ArrowLeft" });
    expect(screen.getAllByText("₹1,00,000.00").length).toBeGreaterThanOrEqual(2);
  });

  it.each([
    ["in the unseen period", 0, 1, ["On data it had not seen: 1 time the rules"]],
    ["only in the tuned period", 4, 0, ["On data it was tuned on: 4 times the rules"]],
    ["in both", 4, 2, ["On data it had not seen: 2 times the rules", "On data it was tuned on: 4 times the rules"]],
    ["in neither", 0, 0, []],
  ])("says when purchases could not be paid %s", async (_, tuned, unseen, said) => {
    const test = {
      ...finished,
      in_sample: { ...finished.in_sample!, unpaid_purchases: tuned },
      out_of_sample: { ...finished.out_of_sample!, unpaid_purchases: unseen },
    };
    renderScreen(<BacktestScreen backtestId="bkt_1" />, api((state) => void (state.backtests = [test])));
    await screen.findByRole("table", { name: "Results" });
    const lines = screen.queryAllByText(/did not pay for one lot/);
    expect(lines).toHaveLength(said.length);
    said.forEach((text, index) => expect(lines[index]).toHaveTextContent(text));
  });

  it("gives the reason when a test could not finish, and shows no numbers", async () => {
    renderScreen(
      <BacktestScreen backtestId="bkt_1" />,
      api((state) => {
        state.backtests = [{ ...finished, status: "FAILED", in_sample: null, out_of_sample: null, assessment: null, failure_reason: "No prices for this period." }];
      }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("No prices for this period.");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});

describe("strategy values", () => {
  it("keeps figures exact and copies rather than changes", () => {
    expect(formatPercent("-23.8200")).toBe("−23.82%");
    expect(formatPercent("0.0000")).toBe("0%");
    expect(formatPercent("100")).toBe("100%");
    expect(parameterError(template.parameters[2]!, "50.01", false)).toBe("At most 50.");
    expect(readableSummary("Values for: params.indicators.fast.period, risk.stop_loss_pct. End.")).toBe("Values for: fast period, stop loss pct. End.");
    const changed = writePath(spec, "params.allocation_pct", "50");
    expect(changed).not.toBe(spec);
    expect(spec.params.allocation_pct).toBe("100");
  });
});
