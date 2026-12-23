import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { AssistantScreen } from "@/features/assistant";
import { IDS, createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const T0 = "2026-12-24T09:15:00Z";
const DECISION = "dec_01jg2m4t6y8a0c2e4g6j8m0p2r";
const source: Schemas["AssistantSource"] = {
  source_id: "S1",
  operation: "getRiskPolicy",
  title: "Risk limits",
  link: `/v1/risk/policies/${IDS.paper}`,
  record_sha256: "a".repeat(64),
  fetched_at: T0,
  fields: [{ name: "max_daily_loss", value: "25000 INR" }],
};

function answering(run: Partial<Schemas["AssistantRun"]>): FakeApi {
  const api = createFakeApi();
  api.state.assistant.run = run;
  return api;
}

describe("assistant (V3-06.06, V3-09.08)", () => {
  it("shows each sentence with its source, and marks one without a record as unverified", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(
      <AssistantScreen />,
      answering({
        sources: [source],
        statements: [
          { kind: "FACT", text: "Set at 2026-12-24T09:15:00.123Z. Recorded reason: MANUAL_OVERRIDE.", basis: "SOURCED", source_ids: ["S1"] },
          { kind: "OBSERVATION", text: "Smaller orders may be easier to follow.", basis: "UNSOURCED", source_ids: [] },
        ],
      }),
    );
    expect(await screen.findByText(/No AI model is connected/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Look into it" })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: "Look into it" }));
    const [sourced, unsourced] = within(await screen.findByRole("list", { name: "What the records show" })).getAllByRole("listitem");
    expect(within(sourced!).getByRole("link", { name: "Source S1" })).toBeInTheDocument();
    expect(within(sourced!).queryByText("Unverified")).not.toBeInTheDocument();
    expect(within(unsourced!).getByText("Unverified")).toBeInTheDocument();
    expect(within(unsourced!).getByText(/No record backs this/)).toBeInTheDocument();
    expect(within(sourced!).getByText("Set at 24 Dec 2026, 09:15:00 UTC. Recorded reason: manual override.")).toBeInTheDocument();
    // The service's path is for software: the link goes to the screen that shows the record.
    expect(screen.getByRole("link", { name: "Open this record's screen", hidden: true })).toHaveAttribute("href", "/risk");
    expect(screen.getAllByText("Simulated").length).toBeGreaterThan(0);
    expect(api.requests.find((item) => item.path === "/v1/assistant/runs")!.body).toEqual({ agent_id: "ORCHESTRATOR", account_id: IDS.paper });
  });

  it("marks a sentence unverified when it claims a source but names none", async () => {
    const user = userEvent.setup();
    renderScreen(<AssistantScreen />, answering({ statements: [{ kind: "FACT", text: "All is well.", basis: "SOURCED", source_ids: [] }] }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Look into it" })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: "Look into it" }));
    expect(await screen.findByText("Unverified")).toBeInTheDocument();
  });

  it("says what was withheld, what could not be read and that an instruction was not followed", async () => {
    const user = userEvent.setup();
    renderScreen(
      <AssistantScreen />,
      answering({ withheld: [{ reason: "PROFIT_CLAIM", count: 2 }], absences: [{ operation: "listHalts", reason: "NOT_YET_AVAILABLE" }], injection_suspected: true }),
    );
    await waitFor(() => expect(screen.getByRole("button", { name: "Look into it" })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: "Look into it" }));
    expect(await screen.findByText(/2 sentences were not shown: it promised or predicted a result/)).toBeInTheDocument();
    expect(screen.getByText(/The list of stops could not be read/)).toBeInTheDocument();
    expect(screen.getByText(/It was not followed/)).toBeInTheDocument();
  });

  it("shows no sentences when the model did not answer", async () => {
    const user = userEvent.setup();
    renderScreen(<AssistantScreen />, answering({ status: "TIMED_OUT" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Look into it" })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: "Look into it" }));
    expect(await screen.findByText(/took too long/)).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "What the records show" })).not.toBeInTheDocument();
  });

  it("explains the decision the person came from", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<AssistantScreen decisionId={DECISION} />);
    expect(await screen.findByLabelText("Decision")).toHaveValue(DECISION);
    await user.click(screen.getByRole("button", { name: "Look into it" }));
    await waitFor(() => expect(api.requests.find((item) => item.path === "/v1/assistant/runs")!.body).toEqual({ agent_id: "SUPPORT_EXPLAINER", decision_id: DECISION }));
  });

  it("follows a suggested next step on the same account, and takes a question only for a model", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(
      <AssistantScreen />,
      answering({ sources: [source], statements: [{ kind: "PLAN_STEP", text: "Ask the risk assistant.", basis: "SOURCED", source_ids: ["S1"], suggested_agent: "RISK_ASSISTANT" }] }),
    );
    await waitFor(() => expect(screen.getByRole("button", { name: "Look into it" })).toBeEnabled());
    expect(screen.queryByLabelText(/Your question/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Look into it" }));
    await user.click(await screen.findByRole("button", { name: "Ask: Limits, stops and refused orders" }));
    await waitFor(() => expect(api.requests.filter((item) => item.path === "/v1/assistant/runs").at(-1)!.body).toEqual({ agent_id: "RISK_ASSISTANT", account_id: IDS.paper }));
  });
});
