import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { EmailAlertsCard } from "@/features/email-alerts";
import { createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const BOT = "A bot stopped by itself";
const SUMMARY = /A summary of the day before/;

describe("alerts by email (V3-06.13)", () => {
  it("is off at first, and asks for the address only once something is wanted", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<EmailAlertsCard />);
    const box = await screen.findByLabelText(BOT);
    for (const item of screen.getAllByRole("checkbox")) expect(item).not.toBeChecked();
    expect(screen.getByText("Email is less private than this app.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send me a code" })).not.toBeInTheDocument();
    await user.click(box);
    expect(await screen.findByRole("button", { name: "Send me a code" })).toBeInTheDocument();
    expect(screen.getByLabelText(BOT)).toBeChecked();
    expect(api.requests.find((item) => item.method === "PUT")?.body).toMatchObject({
      bot_stopped: true, loss_limit: false, price_reached: false, daily_summary: false,
      time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    });
  });

  it("confirms the address with the code, and says when the code is wrong", async () => {
    const user = userEvent.setup();
    const fake = createFakeApi();
    fake.state.emailAlerts.loss_limit = true;
    renderScreen(<EmailAlertsCard />, fake);
    await user.click(await screen.findByRole("button", { name: "Send me a code" }));
    const field = await screen.findByLabelText("Code from the email");
    expect(screen.getByRole("button", { name: "Confirm" })).toBeDisabled();
    await user.type(field, "000000");
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText(/This code is wrong or has expired/)).toBeInTheDocument();
    await user.clear(field);
    await user.type(field, "123456");
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByText("On")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByLabelText("Code from the email")).not.toBeInTheDocument());
  });

  it("says whose morning it is and offers this device's", async () => {
    const user = userEvent.setup();
    const fake = createFakeApi();
    fake.state.emailAlerts = { ...fake.state.emailAlerts, confirmed: true, daily_summary: true, time_zone: "Pacific/Apia" };
    renderScreen(<EmailAlertsCard />, fake);
    expect(await screen.findByLabelText(SUMMARY)).toBeChecked();
    expect(screen.getByText("Your morning is that of Pacific/Apia.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^Use / }));
    await waitFor(() => expect(fake.state.emailAlerts.time_zone).not.toBe("Pacific/Apia"));
  });

  it("offers nothing while the server has no mailbox", async () => {
    const fake = createFakeApi();
    fake.state.emailAlerts.available = false;
    renderScreen(<EmailAlertsCard />, fake);
    expect(await screen.findByText(/not available yet/)).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });
});
