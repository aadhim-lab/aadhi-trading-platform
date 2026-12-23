import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CorporateActionsCard } from "@/features/corporate-actions";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const instrument = (data_source: Schemas["DataSource"]) =>
  ({ ...createFakeApi().state.instruments.find((item) => item.instrument_id === IDS.instrument)!, data_source }) as Schemas["Instrument"];
const split: Schemas["CorporateAction"] = {
  corporate_action_id: "cact_01jg2m4t6y8a0c2e4g6j8m0p2r",
  instrument_id: IDS.instrument,
  type: "SPLIT",
  ex_date: "2024-07-15",
  ratio_old: 1,
  ratio_new: 5,
  factor_numerator: 5,
  factor_denominator: 1,
  currency: "INR",
  origin: "USER_RECORDED",
  data_source: "USER_HISTORY",
  simulated: false,
};

describe("corporate actions (V3-02.02)", () => {
  it("records a dividend with its exact amount, and says the list is not an exchange feed", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<CorporateActionsCard instrument={instrument("USER_HISTORY")} />);
    expect(await screen.findByText("Nothing recorded yet.")).toBeInTheDocument();
    expect(screen.getByText(/not an exchange feed/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Record one" }));
    const save = screen.getByRole("button", { name: "Save record" });
    expect(save).toBeDisabled();
    await user.type(screen.getByLabelText("Ex-date"), "2025-07-15");
    await user.type(screen.getByLabelText("Amount for each share (INR)"), "12.50");
    await user.click(save);
    const list = await screen.findByRole("list", { name: "Corporate actions" });
    expect(within(list).getByText("12.50 INR for each share")).toBeInTheDocument();
    expect(within(list).getByText("15 Jul 2025")).toBeInTheDocument();
    expect(within(list).getByText("Recorded by hand")).toBeInTheDocument();
    const sent = api.requests.find((item) => item.method === "POST")!;
    expect(sent.body).toEqual({ instrument_id: IDS.instrument, type: "DIVIDEND", ex_date: "2025-07-15", cash_per_share: "12.50" });
  });

  it("sends a bonus issue as whole shares and no cash", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<CorporateActionsCard instrument={instrument("USER_HISTORY")} />);
    await user.click(await screen.findByRole("button", { name: "Record one" }));
    await user.selectOptions(screen.getByLabelText("What happened"), "Bonus shares");
    await user.type(screen.getByLabelText("Ex-date"), "2025-07-15");
    await user.type(screen.getByLabelText("For every this many shares held"), "2");
    await user.type(screen.getByLabelText("This many free shares"), "1");
    await user.click(screen.getByRole("button", { name: "Save record" }));
    expect(await screen.findByText("1 free for every 2 held")).toBeInTheDocument();
    expect(api.requests.find((item) => item.method === "POST")!.body).toEqual({ instrument_id: IDS.instrument, type: "BONUS", ex_date: "2025-07-15", ratio_old: 2, ratio_new: 1 });
  });

  it("asks before removing a record, and explains a refusal", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.corporateActions = [split];
    api.failNext("DELETE", `/v1/markets/corporate-actions/${split.corporate_action_id}`, { status: 404, code: "NOT_FOUND" });
    renderScreen(<CorporateActionsCard instrument={instrument("USER_HISTORY")} />, api);
    expect(await screen.findByText("1 became 5")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove Split of 15 Jul 2024" }));
    await user.click(screen.getByRole("button", { name: "Remove record" }));
    expect(await screen.findByText(/Only the person who recorded this/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove record" }));
    expect(await screen.findByText("Nothing recorded yet.")).toBeInTheDocument();
  });

  it("shows the simulated schedule as simulated, without a way to change it", async () => {
    const api = createFakeApi();
    api.state.corporateActions = [{ ...split, origin: "SCHEDULED", data_source: "SYNTHETIC", simulated: true }];
    renderScreen(<CorporateActionsCard instrument={instrument("SYNTHETIC")} />, api);
    expect(await screen.findByText("1 became 5")).toBeInTheDocument();
    expect(screen.getByText("Simulated")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("stays away from an instrument that has none", async () => {
    const { api } = renderScreen(<CorporateActionsCard instrument={instrument("SYNTHETIC")} />);
    await waitFor(() => expect(api.requests.some((item) => item.path === "/v1/markets/corporate-actions")).toBe(true));
    expect(screen.queryByRole("heading", { name: /Splits/ })).not.toBeInTheDocument();
  });
});
