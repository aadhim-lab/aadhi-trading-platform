import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { ReportsScreen } from "@/features/reports";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

function api() {
  const fake = createFakeApi();
  fake.state.accounts = fake.state.accounts.filter((account) => account.account_id === IDS.paper);
  return fake;
}

describe("reports (V3-13.12)", () => {
  it("includes the whole last day, labels the file simulated and offers it", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(<ReportsScreen />, api());
    expect(await screen.findByText("No reports yet")).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Report"), "TRADES");
    fireEvent.change(screen.getByLabelText("First day"), { target: { value: "2026-11-01" } });
    fireEvent.change(screen.getByLabelText("Last day"), { target: { value: "2026-11-30" } });
    await user.click(screen.getByRole("button", { name: "Make the report" }));
    const table = within(await screen.findByRole("table", { name: "Your reports" }));
    const sent = fake.requests.find((item) => item.method === "POST" && item.path === "/v1/reports");
    expect(sent?.body).toEqual({
      kind: "TRADES",
      format: "CSV",
      account_id: IDS.paper,
      from: "2026-11-01T00:00:00Z",
      to: "2026-12-01T00:00:00.000Z",
    });
    expect(table.getByText("2026-11-01 to 2026-11-30")).toBeInTheDocument();
    expect(table.getByText("Simulated")).toBeInTheDocument();
    const id = fake.state.reports[0]!.report_id;
    expect(table.getByRole("link", { name: "Download Trades, CSV" })).toHaveAttribute("href", `/api/v1/reports/${id}/content`);
  });

  it("asks for a fresh report each time, so newer trades are included", async () => {
    const user = userEvent.setup();
    const { api: fake } = renderScreen(<ReportsScreen />, api());
    for (const count of [1, 2]) {
      await user.click(await screen.findByRole("button", { name: "Make the report" }));
      await waitFor(() => expect(fake.state.reports).toHaveLength(count));
    }
  });

  it("does not offer an expired file, and refuses days in the wrong order", async () => {
    const fake = api();
    fake.state.reports = [{ report_id: "rpt_1", kind: "PNL", format: "CSV", account_id: IDS.paper, status: "READY", download_url: null, created_at: "2026-12-01T00:00:00Z", simulated: true }];
    renderScreen(<ReportsScreen />, fake);
    const table = within(await screen.findByRole("table", { name: "Your reports" }));
    expect(table.getByText("Expired")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Download/ })).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("First day"), { target: { value: "2026-11-30" } });
    fireEvent.change(screen.getByLabelText("Last day"), { target: { value: "2026-11-01" } });
    expect(screen.getByRole("button", { name: "Make the report" })).toBeDisabled();
  });
});
