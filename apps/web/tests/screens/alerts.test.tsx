import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { AlertBell, AlertsScreen } from "@/features/alerts";
import { IDS, createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const T0 = "2026-12-24T09:15:00Z";
const alert = (over: Partial<Schemas["Alert"]>): Schemas["Alert"] => ({
  alert_id: "alr_1",
  kind: "UNKNOWN_ORDER",
  severity: "CRITICAL",
  status: "OPEN",
  title: "The outcome of an order is not known",
  detail: "It is being checked with the venue and is not sent again.",
  reason_codes: [],
  subject_type: "ORDER",
  subject_id: "ord_1",
  occurrences: 1,
  first_at: T0,
  last_at: T0,
  simulated: true,
  ...over,
});

function withAlerts(): FakeApi {
  const api = createFakeApi();
  api.state.alerts = [
    alert({}),
    alert({ alert_id: "alr_2", kind: "RISK_REJECTED", severity: "WARNING", title: "An order was refused", detail: "It was over a limit.", subject_type: "RISK_DECISION", subject_id: "rsk_1", occurrences: 3 }),
  ];
  return api;
}

describe("alerts (V3-06.13, V3-17.12)", () => {
  it("lists what is open with where to look into it", async () => {
    renderScreen(<AlertsScreen />, withAlerts());
    const list = within(await screen.findByRole("list", { name: "Alerts" }));
    expect(list.getByText("Urgent")).toBeInTheDocument();
    expect(list.getByRole("link", { name: "See the order" })).toHaveAttribute("href", "/trade?order=ord_1");
    expect(list.getByText(/3 times since/)).toBeInTheDocument();
    expect(list.getAllByText("Simulated")).toHaveLength(2);
  });

  it("lists a reached price apart, counts it on the bell and closes it when seen (V3-04.02)", async () => {
    const user = userEvent.setup();
    const api = withAlerts();
    api.state.notices = [
      { notice_id: "ntc_1", price_alert_id: "pal_1", instrument_id: "ins_1", status: "OPEN", title: "BTCINR is above 9000000 INR", detail: "The price was 9000010 INR, a generated price.", occurrences: 1, first_at: T0, last_at: T0, simulated: true },
    ];
    renderScreen(
      <>
        <AlertBell />
        <AlertsScreen />
      </>,
      api,
    );
    const list = within(await screen.findByRole("list", { name: "Reached prices" }));
    expect(await screen.findByRole("link", { name: "Alerts, 3 not seen yet" })).toBeInTheDocument();
    expect(list.getByText("Simulated")).toBeInTheDocument();
    expect(list.getByRole("link", { name: "See the instrument" })).toHaveAttribute("href", "/markets/ins_1");
    await user.click(list.getByRole("button", { name: "Mark as seen: BTCINR is above 9000000 INR" }));
    await waitFor(() => expect(screen.queryByText("BTCINR is above 9000000 INR")).not.toBeInTheDocument());
    expect(await screen.findByRole("link", { name: "Alerts, 2 not seen yet" })).toBeInTheDocument();
  });

  it("keeps a reached loss limit open after it is seen, whatever its kind, and takes it off the bell's number (V3-06.10)", async () => {
    const user = userEvent.setup();
    const api = withAlerts();
    const notice = { account_id: IDS.paper, status: "OPEN" as const, first_at: T0, simulated: true };
    api.state.accountNotices = [
      { ...notice, notice_id: "ntc_1", kind: "MAX_DAILY_LOSS", title: "An account reached its daily loss limit", detail: "The loss today was 26000 INR and the limit is 25000 INR." },
      { ...notice, notice_id: "ntc_2", kind: "SOMETHING_NEW", title: "An account needs a look", detail: "A kind this app does not know." },
    ];
    renderScreen(
      <>
        <AlertBell />
        <AlertsScreen />
      </>,
      api,
    );
    expect(await screen.findByRole("link", { name: "Alerts, 4 not seen yet" })).toBeInTheDocument();
    const list = within(await screen.findByRole("list", { name: "Account notices" }));
    expect(list.getByText("The loss today was 26000 INR and the limit is 25000 INR.")).toBeInTheDocument();
    expect(list.getByText("An account needs a look")).toBeInTheDocument();
    expect(list.getAllByText("Simulated")).toHaveLength(2);
    await user.click(list.getByRole("button", { name: "Mark as seen: An account reached its daily loss limit" }));
    expect(await screen.findByRole("link", { name: "Alerts, 3 not seen yet" })).toBeInTheDocument();
    expect(list.getByText(/It stays here until it ends/)).toBeInTheDocument();
    expect(list.getAllByText("Still open")).toHaveLength(2);
    expect(list.queryByRole("button", { name: "Mark as seen: An account reached its daily loss limit" })).not.toBeInTheDocument();
  });

  it("leads from a bot that stopped by itself to the bots (V3-09.25)", async () => {
    const api = withAlerts();
    api.state.accountNotices = [
      { account_id: IDS.paper, status: "OPEN", first_at: T0, simulated: true, notice_id: "ntc_3", kind: "BOT_STOPPED", title: "A bot stopped by itself", detail: "Risk refused its orders." },
    ];
    renderScreen(<AlertsScreen />, api);
    const list = within(await screen.findByRole("list", { name: "Account notices" }));
    expect(list.getByRole("link", { name: "See the bots" })).toHaveAttribute("href", "/bots");
  });

  it("keeps an unknown order open after it is seen, and closes a refusal", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<AlertsScreen />, withAlerts());
    await user.click(await screen.findByRole("button", { name: "Mark as seen: The outcome of an order is not known" }));
    await waitFor(() => expect(api.state.alerts[0]!.acknowledged_at).toBeTruthy());
    expect(await screen.findByText(/Seen/)).toBeInTheDocument();
    expect(screen.getByText("The outcome of an order is not known")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Mark as seen: An order was refused" }));
    await waitFor(() => expect(screen.queryByText("An order was refused")).not.toBeInTheDocument());
  });

  it("counts on the bell, and shows no number when the count cannot be read", async () => {
    const { unmount } = renderScreen(<AlertBell />, withAlerts());
    expect(await screen.findByRole("link", { name: "Alerts, 2 not seen yet" })).toHaveAttribute("href", "/alerts");
    unmount();
    const api = withAlerts();
    api.failNext("GET", "/v1/alerts", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<AlertBell />, api);
    await waitFor(() => expect(api.requests.some((item) => item.path === "/v1/alerts")).toBe(true));
    expect(screen.getByRole("link", { name: "Alerts" })).toBeInTheDocument();
  });
});
