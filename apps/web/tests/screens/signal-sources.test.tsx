import type { Schemas } from "@aadhi/contracts";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { SignalSourcesScreen } from "@/features/signal-sources";
import { createFakeApi, IDS } from "../support/fake-api";
import { renderScreen } from "../support/render";

const KEY = `${"A".repeat(42)}B=`;
const T0 = "2026-12-28T09:15:00Z";

const source: Schemas["SignalSource"] = {
  source_id: "sgs_1",
  kind: "SIGNED_PROGRAM",
  name: "My vendor",
  account_id: IDS.paper,
  status: "ACTIVE",
  strategies: [{ strategy_ref: "trend", strategy_version_id: "stv_1" }],
  instruments: [{ instrument_id: IDS.instrument, symbol: "RELIANCE", venue: "SIM" }],
  max_quantity: "10",
  max_per_minute: 10,
  keys: [{ key_id: "sgk_1", public_key: KEY, created_at: T0, ends_at: null }],
  created_by: IDS.user,
  created_at: T0,
  revoked_at: null,
};

const receipt = (more: Partial<Schemas["SignalReceipt"]>): Schemas["SignalReceipt"] => ({
  signal_id: "sig_1",
  status: "ACCEPTED_AS_CANDIDATE",
  received_at: T0,
  source_id: "sgs_1",
  external_id: "vendor-1",
  side: "BUY",
  quantity: "2",
  simulated: true,
  ...more,
});

describe("signals from outside (V3-28.03)", () => {
  it("lists what a source may say and what it said, with the reason when it was refused", async () => {
    const api = createFakeApi();
    api.state.signalSources = [source];
    api.state.signals = [
      receipt({ instrument_id: IDS.instrument, candidate_id: "cnd_1", decision_code: "NO_TRADE" }),
      receipt({ signal_id: "sig_2", external_id: "vendor-2", status: "REJECTED", reason_code: "STALE", detail: "The signal was sent more than five minutes ago." }),
    ];
    renderScreen(<SignalSourcesScreen />, api);
    expect(await screen.findByText("My vendor")).toBeInTheDocument();
    expect(screen.getByText("RELIANCE (SIM)")).toBeInTheDocument();
    const sent = screen.getByRole("region", { name: "What it sent" });
    expect(await within(sent).findByText("Assessed")).toBeInTheDocument();
    expect(within(sent).getByText(/Buy 2 RELIANCE\. The rules say/)).toBeInTheDocument();
    expect(within(sent).getByRole("link", { name: "See why" })).toHaveAttribute("href", "/strategies/opportunities/cnd_1");
    expect(within(sent).getByText("The signal was sent more than five minutes ago.")).toBeInTheDocument();
    expect(screen.getByText(/never becomes an order by itself/)).toBeInTheDocument();
  });

  it("ends a source only after the person has read what that means", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.signalSources = [source];
    renderScreen(<SignalSourcesScreen />, api);
    await user.click(await screen.findByRole("button", { name: "Revoke" }));
    expect(screen.getByText(/This cannot be undone/)).toBeInTheDocument();
    expect(api.requests.some((item) => item.path.endsWith("/revoke"))).toBe(false);
    await user.click(screen.getByRole("button", { name: "Revoke it" }));
    expect(await screen.findByText("Revoked")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change the key" })).not.toBeInTheDocument();
  });

  it("changes the key with an overlap", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.signalSources = [source];
    renderScreen(<SignalSourcesScreen />, api);
    await user.click(await screen.findByRole("button", { name: "Change the key" }));
    const use = screen.getByRole("button", { name: "Use this key" });
    await user.type(screen.getByLabelText("New public key"), "-----BEGIN PRIVATE KEY-----");
    expect(use).toBeDisabled();
    await user.clear(screen.getByLabelText("New public key"));
    await user.type(screen.getByLabelText("New public key"), KEY);
    await user.selectOptions(screen.getByLabelText("The earlier key ends"), "In one hour");
    await user.click(use);
    expect(await screen.findByRole("button", { name: "Change the key" })).toBeInTheDocument();
    expect(api.requests.find((item) => item.path === "/v1/signal-sources/sgs_1/keys")!.body).toEqual({ public_key: KEY, overlap_hours: 1 });
  });
});
