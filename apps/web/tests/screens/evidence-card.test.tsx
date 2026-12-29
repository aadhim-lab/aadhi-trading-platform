import type { Schemas } from "@aadhi/contracts";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { EvidenceCard, evidenceFor } from "@/features/evidence-card";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const money = (amount: string) => ({ amount, currency: "INR" });
const version = (number: number, risk: Record<string, string> = {}): Schemas["StrategyVersion"] => ({
  strategy_version_id: `stv_${number}`,
  strategy_id: "stg_1",
  version: number,
  spec: { kind: "TREND_FOLLOWING", interval: "1d", params: {}, risk },
  spec_hash: "b".repeat(64),
  sdk_version: "1",
  created_by: IDS.user,
  created_at: "2026-12-01T09:15:00Z",
});
const metrics = (over: Partial<Schemas["BacktestMetrics"]> = {}): Schemas["BacktestMetrics"] => ({
  net_pnl: money("-1200.00"),
  gross_pnl: money("300.00"),
  total_costs: money("1500.00"),
  return_pct: "-1.2000",
  return_low_pct: "-6.1000",
  return_high_pct: "4.0000",
  benchmark_return_pct: "8.5000",
  cash_return_pct: "0",
  max_drawdown_pct: "12.4000",
  benchmark_max_drawdown_pct: "20.0000",
  stressed_net_pnl: money("-2700.00"),
  trades: 14,
  from: "2025-01-01T00:00:00Z",
  to: "2025-12-31T00:00:00Z",
  ...over,
});
const backtest = (id: string, over: Partial<Schemas["Backtest"]> = {}): Schemas["Backtest"] => ({
  backtest_id: id,
  status: "SUCCEEDED",
  strategy_id: "stg_1",
  request: {
    strategy_version_id: "stv_2",
    instrument_ids: [IDS.instrument],
    from: "2024-01-01T00:00:00Z",
    to: "2025-12-31T00:00:00Z",
    initial_capital: money("100000"),
    cost_model_version: "in-equity-delivery-v1",
    mode: "WALK_FORWARD",
    seed: 0,
  },
  dataset_hash: "e".repeat(64),
  engine_version: "backtest@3",
  data_source: "SYNTHETIC",
  in_sample: metrics({ return_pct: "30.0000" }),
  out_of_sample: metrics(),
  attempts_before_this: 3,
  assessment: { verdict: "BASELINE_STRONGER", reasons: [], plain_reason: "Buying and holding did better.", judged_on: "OUT_OF_SAMPLE", gate_version: "1" },
  created_at: "2026-12-01T09:15:00Z",
  simulated: true,
  ...over,
});
const check = (over: Partial<Schemas["ExperimentResult"]> = {}): Schemas["ExperimentResult"] => ({
  evaluation_id: "evl_1",
  protocol: {
    strategy_version_id: "stv_2",
    baseline: "CASH",
    primary_metric: "NET_RETURN",
    holdout_from: "2026-01-01T00:00:00Z",
    holdout_to: "2026-06-01T00:00:00Z",
    min_days: 90,
  },
  protocol_hash: "d".repeat(64),
  status: "FAILED",
  metrics: metrics({ return_pct: "-3.0000" }),
  simulated: true,
  ...over,
});

describe("Evidence Card (V3-04.15)", () => {
  it("shows the test data and its version, the benchmark, the risk and the limits", async () => {
    const api = createFakeApi();
    api.state.backtests = [backtest("bkt_1")];
    renderScreen(<EvidenceCard strategyId="stg_1" versions={[version(2, { stop_loss_pct: "5.0" })]} />, api);
    const data = within(await screen.findByRole("region", { name: "Test data" }));
    expect(data.getByText("2025-01-01 to 2025-12-31")).toBeInTheDocument();
    expect(data.getByTitle("e".repeat(64))).toBeInTheDocument();
    expect(data.getByText("backtest@3")).toBeInTheDocument();
    const benchmark = within(screen.getByRole("region", { name: "Against doing something simpler" }));
    // The figure on unseen prices, not the better one it was tuned on.
    expect(benchmark.getByText("−1.2%")).toBeInTheDocument();
    expect(benchmark.getByText("8.5%")).toBeInTheDocument();
    expect(screen.queryByText("30%")).not.toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Risk" })).getByText("12.4%")).toBeInTheDocument();
    const limits = within(screen.getByRole("region", { name: "Limits" }));
    expect(limits.getByText("5%")).toBeInTheDocument();
    expect(limits.getByText(/3 earlier tests/)).toBeInTheDocument();
    expect(screen.getByText("Buy and hold did as well or better")).toBeInTheDocument();
    expect(screen.getByText("Simulated")).toBeInTheDocument();
    expect(screen.getByText(/These prices are made up/)).toBeInTheDocument();
  });

  it.each([
    ["1", 1, /^1 time the rules wanted to buy and the money left did not pay for one lot\. .*says little about the rules\.$/],
    ["several", 12, /^12 times the rules wanted to buy and the money left did not pay for one lot\. .*says little about the rules\.$/],
  ])("says when the money did not pay for one lot of a future or option: %s", async (_, count, said) => {
    const api = createFakeApi();
    api.state.backtests = [backtest("bkt_1", { out_of_sample: metrics({ unpaid_purchases: count }) })];
    renderScreen(<EvidenceCard strategyId="stg_1" versions={[version(2)]} />, api);
    expect(await screen.findByText(said)).toBeInTheDocument();
  });

  it("takes a final check before a test, and the newest of each, not the best", () => {
    const worse = backtest("bkt_new");
    const better = backtest("bkt_old", { out_of_sample: metrics({ return_pct: "40.0000" }) });
    expect(evidenceFor("stv_2", [], [worse, better])?.href).toBe("/strategies/backtests/bkt_new");
    const single = backtest("bkt_single", { out_of_sample: null });
    expect(evidenceFor("stv_2", [], [single, better])?.href).toBe("/strategies/backtests/bkt_old");
    expect(evidenceFor("stv_2", [], [single])?.unseen).toBe(false);
    expect(evidenceFor("stv_2", [check()], [better])?.metrics.return_pct).toBe("-3.0000");
    // A check that could not run says nothing, and neither does a test that failed.
    expect(evidenceFor("stv_2", [check({ metrics: null })], [better])?.kind).toBe("TEST");
    expect(evidenceFor("stv_2", [], [backtest("bkt_x", { status: "FAILED" })])).toBeNull();
  });

  it("keeps the price provider's line with the evidence (V3-14.05)", async () => {
    const line = "Contains figures derived from CoinDCX prices. Not for sharing.";
    const api = createFakeApi();
    api.state.backtests = [{ ...backtest("bkt_1"), sharing_notice: line }];
    renderScreen(<EvidenceCard strategyId="stg_1" versions={[version(2)]} />, api);
    expect(await screen.findByText(line)).toBeInTheDocument();
  });

  it("does not lend one version the results of another, and says when there is no stop loss", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.backtests = [backtest("bkt_1")];
    renderScreen(<EvidenceCard strategyId="stg_1" versions={[version(1), version(2)]} />, api);
    await screen.findByRole("region", { name: "Risk" });
    await user.selectOptions(screen.getByLabelText("Evidence for"), "Version 1");
    expect(screen.getByText(/Version 1 has no finished test, so nothing supports it yet/)).toBeInTheDocument();
    expect(screen.getByText(/The rules have no stop loss/)).toBeInTheDocument();
    expect(screen.queryByText("−1.2%")).not.toBeInTheDocument();
  });

  it("shows a stop that only moves after a rise, and still says that there is no stop loss before it (V3-08.01)", async () => {
    const api = createFakeApi();
    api.state.backtests = [backtest("bkt_1")];
    renderScreen(<EvidenceCard strategyId="stg_1" versions={[version(2, { breakeven_after_pct: "10" })]} />, api);
    await screen.findByRole("region", { name: "Risk" });
    expect(screen.getByText("Moves the stop up to the cost after a rise of")).toBeInTheDocument();
    expect(screen.getByText(/The rules have no stop loss/)).toBeInTheDocument();
  });

  it("shows a first target with its part, which is no stop loss either (V3-08.01)", async () => {
    const api = createFakeApi();
    api.state.backtests = [backtest("bkt_1")];
    const spec = { kind: "TREND_FOLLOWING", interval: "1d", params: {}, risk: { first_target: { rise_pct: "10", sell_pct: "50" } } };
    renderScreen(<EvidenceCard strategyId="stg_1" versions={[{ ...version(2), spec }]} />, api);
    await screen.findByRole("region", { name: "Risk" });
    expect(screen.getByText("Sells a part once after a rise of")).toBeInTheDocument();
    expect(screen.getByText("The part sold then")).toBeInTheDocument();
    expect(screen.getByText(/The rules have no stop loss/)).toBeInTheDocument();
  });
});
