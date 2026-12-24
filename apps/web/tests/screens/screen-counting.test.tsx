import { readdirSync } from "node:fs";
import path from "node:path";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ScreenCounter } from "@/components/shell/screen-counter";
import { SettingsScreen } from "@/features/settings";
import { screenOf } from "@/lib/screens";
import { createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const at = vi.hoisted(() => ({ path: "/" }));
vi.mock("next/navigation", async (original) => ({ ...(await original<object>()), usePathname: () => at.path }));

const LABEL = "Count which screens I open";
const sent = (api: FakeApi) => api.requests.filter((item) => item.path === "/v1/product-events").map((item) => item.body);
const asked = (api: FakeApi) => api.requests.some((item) => item.path === "/v1/me/product-analytics");

beforeEach(() => {
  at.path = "/markets/ins_01jg2m4t6y8a0c2e4g6j8m0p2r";
});

describe("counting screens by consent (V3-06.20)", () => {
  it("is off at first, shows the server's notice and saves the version that was shown", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<SettingsScreen theme="system" />);
    const box = await screen.findByLabelText(LABEL);
    expect(box).not.toBeChecked();
    expect(screen.getByText("We would count which screens you open.")).toBeInTheDocument();
    await user.click(box);
    await waitFor(() => expect(screen.getByLabelText(LABEL)).toBeChecked());
    await user.click(screen.getByLabelText(LABEL));
    await waitFor(() => expect(screen.getByLabelText(LABEL)).not.toBeChecked());
    expect(api.requests.filter((item) => item.method === "PUT").map((item) => item.body)).toEqual([
      { allowed: true, notice_version: 1 },
      { allowed: false, notice_version: 1 },
    ]);
  });

  it("does not take a yes to an old notice, and shows the new one", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<SettingsScreen theme="system" />);
    const box = await screen.findByLabelText(LABEL);
    api.state.productAnalytics = { ...api.state.productAnalytics, notice_version: 2, notice: "The newer notice." };
    await user.click(box);
    expect(await screen.findByText("The newer notice.")).toBeInTheDocument();
    expect(screen.getByText(/This notice has changed, so your choice was not saved/)).toBeInTheDocument();
    expect(screen.getByLabelText(LABEL)).not.toBeChecked();
  });

  it("sends nothing without consent", async () => {
    const { api } = renderScreen(<ScreenCounter />);
    await waitFor(() => expect(asked(api)).toBe(true));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(sent(api)).toEqual([]);
  });

  it("sends only the name of the screen, never the address with its ID", async () => {
    const api = createFakeApi();
    api.state.productAnalytics.allowed = true;
    renderScreen(<ScreenCounter />, api);
    await waitFor(() => expect(sent(api)).toEqual([{ client: "WEB", screens: ["INSTRUMENT"] }]));
  });

  it("has a name for every screen of the app", () => {
    const root = path.resolve(__dirname, "../../src/app/(app)");
    const pages = readdirSync(root, { recursive: true, encoding: "utf8" })
      .filter((file) => path.basename(file) === "page.tsx")
      .map((file) => `/${path.dirname(file)}`.replace(/^\/\.$/, "/").replaceAll(/\[\w+\]/g, "id_1"));
    expect(pages.length).toBeGreaterThan(20);
    expect(pages.filter((page) => screenOf(page) === null)).toEqual([]);
  });
});
