import type { Schemas } from "@aadhi/contracts";
import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { EvaluationScreen, EvaluationsCard, firstUnseenDay } from "@/features/evaluations";
import { VersionComparisonScreen } from "@/features/version-comparison";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const money = (amount: string) => ({ amount, currency: "INR" });
const spec = { kind: "TREND_FOLLOWING", interval: "1d", params: {} };
const version = (number: number): Schemas["StrategyVersion"] => ({
  strategy_version_id: `stv_${number}`,
  strategy_id: "stg_1",
  version: number,
  spec,
  spec_hash: "b".repeat(64),
  sdk_version: "1",
  created_by: IDS.user,
  created_at: "2026-12-01T09:15:00Z",
});
const strategy: Schemas["Strategy"] = {
  strategy_id: "stg_1",
  tenant_id: IDS.tenant,
  name: "Trend one",
  kind: "TREND_FOLLOWING",
  status: "DRAFT",
  created_by: IDS.user,
  created_at: "2026-12-01T09:15:00Z",
  draft_spec: spec,
  versions: [version(1), version(2)],
};
const test = (to: string): Schemas["Backtest"] => ({
  backtest_id: "bkt_1",
  status: "SUCCEEDED",
  strategy_id: "stg_1",
  request: {
    strategy_version_id: "stv_1",
    instrument_ids: [IDS.instrument],
    from: "2024-01-01T00:00:00Z",
    to,
    initial_capital: money("100000"),
    cost_model_version: "in-equity-delivery-v1",
    mode: "SINGLE",
    seed: 0,
  },
  effective_to: to,
  created_at: "2026-12-01T09:15:00Z",
  simulated: true,
});
const metrics: Schemas["BacktestMetrics"] = {
  net_pnl: money("-120.50"),
  gross_pnl: money("10.00"),
  total_costs: money("130.50"),
  return_pct: "-0.1205",
  max_drawdown_pct: "2.0000",
  trades: 4,
};
const failed: Schemas["ExperimentResult"] = {
  evaluation_id: "evl_1",
  strategy_id: "stg_1",
  protocol: {
    strategy_version_id: "stv_1",
    baseline: "CASH",
    primary_metric: "NET_RETURN",
    holdout_from: "2026-01-01T00:00:00Z",
    holdout_to: "2026-06-01T00:00:00Z",
    min_days: 90,
  },
  protocol_hash: "d".repeat(64),
  status: "FAILED",
  reasons: ["NOT_PROFITABLE_AFTER_COSTS"],
  plain_reason: "After costs the strategy did not make money on the held-out data.",
  metrics,
  primary_value: "-0.1205",
  baseline_value: "0",
  earlier_evaluations: 2,
  data_source: "SYNTHETIC",
  simulated: true,
};

function api() {
  const fake = createFakeApi();
  fake.state.strategies = [structuredClone(strategy)];
  return fake;
}

describe("final checks on unseen prices (V3-13.17, V3-25.01)", () => {
  it("fixes a plan that starts after everything a test has read, and says it runs once", async () => {
    const user = userEvent.setup();
    const fake = api();
    fake.state.backtests = [test("2025-06-30T00:00:00Z")];
    renderScreen(<EvaluationsCard strategy={strategy} mayPlan />, fake);
    await user.click(await screen.findByRole("button", { name: "Plan one" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(/This runs once/)).toBeInTheDocument();
    // Only a tested version can be checked.
    expect(within(dialog).getByLabelText("Rules to check")).toHaveValue("stv_1");
    expect(within(dialog).queryByRole("option", { name: "Version 2" })).not.toBeInTheDocument();
    const from = within(dialog).getByLabelText("From");
    expect(from).toHaveValue("2025-06-30");
    const run = within(dialog).getByRole("button", { name: "Lock the plan and run it" });
    fireEvent.change(from, { target: { value: "2025-06-01" } });
    expect(within(dialog).getByText("A test already read prices up to 2025-06-30.")).toBeInTheDocument();
    expect(run).toBeDisabled();
    fireEvent.change(from, { target: { value: "2025-07-01" } });
    fireEvent.change(within(dialog).getByLabelText("To"), { target: { value: "2025-12-01" } });
    await user.selectOptions(within(dialog).getByLabelText("What it must beat"), "Keeping cash");
    await user.click(run);
    expect(fake.requests.find((item) => item.method === "POST")!.body).toEqual({
      strategy_version_id: "stv_1",
      baseline: "CASH",
      primary_metric: "NET_RETURN",
      holdout_from: "2025-07-01T00:00:00Z",
      holdout_to: "2025-12-01T00:00:00Z",
      min_days: 30,
    });
  });

  it("says so when tests have read nearly everything", async () => {
    const user = userEvent.setup();
    const fake = api();
    fake.state.backtests = [test(new Date().toISOString())];
    renderScreen(<EvaluationsCard strategy={strategy} mayPlan />, fake);
    await user.click(await screen.findByRole("button", { name: "Plan one" }));
    expect(await screen.findByText(/fewer than 30 unseen days are left/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Lock the plan and run it" })).toBeDisabled();
  });

  it("keeps a failed check in the list and offers no plan to someone who may only read", async () => {
    const fake = api();
    fake.state.evaluations = [failed];
    renderScreen(<EvaluationsCard strategy={strategy} mayPlan={false} />, fake);
    const table = await screen.findByRole("table", { name: "Final checks on unseen prices" });
    expect(within(table).getByText("Did not pass")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Plan one" })).not.toBeInTheDocument();
  });

  it("shows the reason, the exact loss, the earlier tries and that prices are made up", async () => {
    const fake = api();
    fake.state.evaluations = [failed];
    renderScreen(<EvaluationScreen evaluationId="evl_1" />, fake);
    expect(await screen.findByText(failed.plain_reason!)).toBeInTheDocument();
    expect(screen.getByText(/2 final checks were registered for this strategy before/)).toBeInTheDocument();
    expect(screen.getByText(/−₹120\.50/)).toHaveTextContent("(loss)");
    expect(screen.getByText(/made up by the platform/)).toBeInTheDocument();
    expect(screen.getByText("Simulated")).toBeInTheDocument();
  });

  it("keeps the price provider's line with a final check and with a comparison (V3-14.05)", async () => {
    const line = "Contains figures derived from CoinDCX prices. Not for sharing.";
    const fake = api();
    fake.state.evaluations = [{ ...failed, sharing_notice: line }];
    const view = renderScreen(<EvaluationScreen evaluationId="evl_1" />, fake);
    expect(await screen.findByText(line)).toBeInTheDocument();
    view.unmount();
    const side = (version: number) => ({ strategy_version_id: `stv_${version}`, version, spec_hash: "a".repeat(64), summary: "Rules." });
    fake.state.comparison = {
      strategy_id: "stg_1",
      from: side(1),
      to: side(2),
      changes: [],
      review_cues: [],
      results_comparable: true,
      sharing_notice: line,
      simulated: true,
    };
    renderScreen(<VersionComparisonScreen strategyId="stg_1" />, fake);
    expect(await screen.findByText(line)).toBeInTheDocument();
  });

  it("never calls a check passed before a second person confirmed it", async () => {
    const fake = api();
    fake.state.evaluations = [{ ...failed, status: "AWAITING_SIGN_OFF", reasons: [], plain_reason: "Every criterion was met." }];
    renderScreen(<EvaluationScreen evaluationId="evl_1" />, fake);
    expect(await screen.findByText("Met its plan, not yet confirmed")).toBeInTheDocument();
    expect(screen.queryByText(/^Passed/)).not.toBeInTheDocument();
  });

  it("rounds the last price read up to a whole day", () => {
    expect(firstUnseenDay([test("2025-06-30T00:00:00Z"), test("2025-06-30T10:00:00Z")])).toBe("2025-07-01");
    expect(firstUnseenDay([])).toBe("");
  });
});

describe("comparing two versions (V3-09.05)", () => {
  const side = (number: number, change: Partial<Schemas["StrategyVersionEvidence"]> = {}): Schemas["StrategyVersionEvidence"] => ({
    strategy_version_id: `stv_${number}`,
    version: number,
    spec_hash: "b".repeat(64),
    summary: `Rules of version ${number}.`,
    ...change,
  });

  it("shows what changed in words, the cues, and warns when tests cannot be compared", async () => {
    const fake = api();
    fake.state.comparison = {
      strategy_id: "stg_1",
      from: side(1, { backtest_id: "bkt_1", verdict: "NOT_ENOUGH_EVIDENCE", judged_on: "IN_SAMPLE_ONLY", metrics }),
      to: side(2, { backtest_id: "bkt_2", verdict: "LIKELY_OVERFIT", judged_on: "OUT_OF_SAMPLE", metrics: { ...metrics, net_pnl: money("55.25") } }),
      changes: [
        { path: "risk.stop_loss_pct", before: "8", after: null },
        { path: "tunable.params.indicators.fast.period", before: null, after: "[10,20]" },
      ],
      review_cues: [{ code: "STOP_REMOVED", text: "The later version has no stop-loss where the earlier one had one." }],
      results_comparable: false,
      simulated: true,
    };
    renderScreen(<VersionComparisonScreen strategyId="stg_1" />, fake);
    const changes = await screen.findByRole("table", { name: "What changed" });
    expect(within(changes).getByRole("row", { name: "Stop loss (%) 8 Not set" })).toBeInTheDocument();
    expect(within(changes).getByRole("row", { name: "Values to try for fast period Not set 10, 20" })).toBeInTheDocument();
    expect(screen.getByText(/has no stop-loss/)).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent("Do not set their figures against each other.");
    expect(within(screen.getByRole("table", { name: "What the tests showed" })).getByText(/\+₹55\.25/)).toBeInTheDocument();
    expect(fake.requests.find((item) => item.path.endsWith("/compare"))!.query.get("from_version_id")).toBe("stv_1");
  });
});
