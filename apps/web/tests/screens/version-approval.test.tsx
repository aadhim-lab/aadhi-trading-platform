import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { NewBotScreen } from "@/features/bot-create";
import { BotScreen } from "@/features/bots";
import { StrategyScreen } from "@/features/strategies";
import { IDS, createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const T0 = "2026-12-24T09:15:00Z";
const OTHER = "usr_01jg2m4t6y8a0c2e4g6j8m0p9z";
const hash = (number: number) => String(number).repeat(64);
const review = (number: number, over: Partial<Schemas["StrategyVersionReview"]> = {}): Schemas["StrategyVersionReview"] => ({
  status: "APPROVED",
  spec_hash: hash(number),
  decided_by: OTHER,
  decided_at: T0,
  independent: true,
  ...over,
});
const version = (number: number, over: Partial<Schemas["StrategyVersion"]> = {}): Schemas["StrategyVersion"] => ({
  strategy_version_id: `stv_${number}`,
  strategy_id: "stg_1",
  version: number,
  spec: { kind: "TREND_FOLLOWING", interval: "1d", params: {} },
  spec_hash: hash(number),
  sdk_version: "1",
  created_by: IDS.user,
  created_at: T0,
  ...over,
});

function api(role: Schemas["Role"], versions: Schemas["StrategyVersion"][], current: string | null = null): FakeApi {
  const fake = createFakeApi();
  fake.state.me.membership.roles = [role];
  fake.state.strategies = [
    { strategy_id: "stg_1", tenant_id: IDS.tenant, name: "Trend one", kind: "TREND_FOLLOWING", status: "DRAFT", created_by: IDS.user, created_at: T0, versions, current_version_id: current },
  ];
  return fake;
}

const list = async () => within(await screen.findByRole("list", { name: "Versions and their approval" }));

describe("approving a strategy version (V3-08.07)", () => {
  it("lets one person approve their own rules, and never calls that independent", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(<StrategyScreen strategyId="stg_1" />, api("RETAIL_TRADER", [version(1)]));
    expect(await screen.findByText(/No version is approved, so no bot can run this strategy yet/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Run as a bot" })).not.toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Review version 1" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText(/recorded as your own review, not an independent one/)).toBeInTheDocument();
    expect(await dialog.findByText(/^Version 1 buys when the fast average/)).toBeInTheDocument();
    expect(await dialog.findByText("No finished test found")).toBeInTheDocument();
    await user.click(dialog.getByText("Show the rules as code"));
    expect(dialog.getByRole("region", { name: "The rules as code" })).toHaveTextContent("# code of version 1");
    await user.type(dialog.getByLabelText("Note (optional)"), "Read it twice.");
    await user.click(dialog.getByRole("button", { name: "Approve version 1" }));
    const versions = await list();
    expect(await versions.findByText("In force")).toBeInTheDocument();
    expect(versions.getByText(/Your own review, not an independent one/)).toBeInTheDocument();
    expect(versions.queryByText(/second person/)).not.toBeInTheDocument();
    expect(fake.requests.find((item) => item.path.endsWith("/decision"))!.body).toEqual({ spec_hash: hash(1), decision: "APPROVE", note: "Read it twice." });
    expect(await screen.findByRole("link", { name: "Run as a bot" })).toBeInTheDocument();
  });

  it("tells an author in an organisation who approves, without offering it to them", async () => {
    renderScreen(<StrategyScreen strategyId="stg_1" />, api("TENANT_ADMIN", [version(1)]));
    expect(await screen.findByText(/a risk officer or workspace administrator who did not write it/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review version 1" })).not.toBeInTheDocument();
  });

  it("counts a person who saved the same rules again as their author", async () => {
    renderScreen(<StrategyScreen strategyId="stg_1" />, api("RISK_OFFICER", [version(1, { created_by: OTHER }), version(2, { spec_hash: hash(1) }), version(3, { created_by: OTHER })]));
    expect(await screen.findByRole("button", { name: "Review version 3" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review version 1" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review version 2" })).not.toBeInTheDocument();
  });

  it("lets a second person decide, and shows a refusal in the server's own words", async () => {
    const user = userEvent.setup();
    const fake = api("RISK_OFFICER", [version(1, { created_by: OTHER })]);
    const words = "In an organisation a strategy version is approved by a second person.";
    fake.failNext("POST", "/v1/strategy-versions/stv_1/decision", { status: 403, code: "FORBIDDEN", detail: words });
    renderScreen(<StrategyScreen strategyId="stg_1" />, fake);
    await user.click(await screen.findByRole("button", { name: "Review version 1" }));
    const dialog = within(await screen.findByRole("dialog"));
    await user.click(dialog.getByRole("button", { name: "Reject" }));
    expect(await dialog.findByText(words)).toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "Reject" }));
    const versions = await list();
    expect(await versions.findByText("Rejected")).toBeInTheDocument();
    expect(versions.getByText(/Reviewed by you, who did not write it/)).toBeInTheDocument();
    // Decided once: neither a second review nor a way to put it in force.
    expect(versions.queryByRole("button")).not.toBeInTheDocument();
  });

  it("goes back only to an approved version", async () => {
    const user = userEvent.setup();
    const versions = [version(1, { review: review(1) }), version(2, { review: review(2, { status: "REJECTED" }) }), version(3, { review: review(3) }), version(4)];
    const { api: fake } = renderScreen(<StrategyScreen strategyId="stg_1" />, api("RESEARCHER", versions, "stv_3"));
    const shown = await list();
    await waitFor(() => expect(shown.getAllByRole("button").map((item) => item.textContent)).toEqual(["Use version 1"]));
    await user.click(shown.getByRole("button", { name: "Use version 1" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Use version 1" }));
    expect(await screen.findByText(/A new bot follows version 1\./)).toBeInTheDocument();
    expect(fake.requests.find((item) => item.path.endsWith("/rollback"))!.body).toEqual({ strategy_version_id: "stv_1", spec_hash: hash(1) });
  });
});

describe("bots follow approved versions only (V3-08.07)", () => {
  it("sets a bot up on the version in force, not on a newer one", async () => {
    renderScreen(<NewBotScreen strategyId="stg_1" />, api("RETAIL_TRADER", [version(1, { review: review(1) }), version(2)], "stv_1"));
    expect(await screen.findByText(/It follows version 1, the approved one in force/)).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Trend one, version 1" })).toBeInTheDocument();
  });

  it("does not set one up on rules nobody approved, and leads to the approval", async () => {
    renderScreen(<NewBotScreen strategyId="stg_1" />, api("RETAIL_TRADER", [version(1)]));
    expect(await screen.findByText(/No version of this strategy is approved/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to its approval" })).toHaveAttribute("href", "/strategies/stg_1");
    expect(screen.getByRole("button", { name: "Create the bot" })).toBeDisabled();
  });

  it("does not offer to start a bot whose version is not approved", async () => {
    const fake = api("RETAIL_TRADER", [version(1)]);
    fake.state.mandates = [];
    fake.state.bots = [
      {
        bot_id: "bot_1", name: "Old bot", account_id: IDS.paper, kind: "TREND_FOLLOWING", strategy_version_id: "stv_1", mandate_id: "mdt_1", instrument_ids: [IDS.instrument],
        schedule: { kind: "CONTINUOUS", timezone: "Asia/Kolkata" }, state: "STOPPED", created_at: T0, mode: "PAPER", simulated: true,
      },
    ];
    renderScreen(<BotScreen botId="bot_1" />, fake);
    expect(await screen.findByText(/This version has not been approved, so no bot can be started on it/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start" })).toBeDisabled();
  });
});
