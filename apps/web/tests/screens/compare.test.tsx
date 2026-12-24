import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CompareScreen } from "@/features/compare";
import { NewsCard } from "@/features/news";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

describe("charts side by side (V3-29.02)", () => {
  it("asks for all instruments at once and reads the same moment in every chart", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<CompareScreen initial={[IDS.instrument, IDS.crypto]} />);
    const [first, second] = await screen.findAllByRole("img", { name: /Price history/ });
    expect(api.requests.find((item) => item.path === "/v1/markets/candles/compare")!.query.get("instrument_ids")).toBe(`${IDS.instrument},${IDS.crypto}`);
    // The second market has no candle at the first moment, and no other stands in for it.
    first!.focus();
    await user.keyboard("{ArrowLeft}");
    expect(within(first!.closest("figure")!).getByText("2,940.00")).toBeInTheDocument();
    expect(within(second!.closest("figure")!).getByText("No trades then")).toBeInTheDocument();
    await user.keyboard("{ArrowRight}");
    expect(within(second!.closest("figure")!).queryByText("No trades then")).not.toBeInTheDocument();
    expect(screen.getAllByText("Simulated").length).toBeGreaterThan(1);
  });

  it("removes a chart and keeps the choice in the address", async () => {
    const user = userEvent.setup();
    renderScreen(<CompareScreen initial={[IDS.instrument, IDS.crypto]} />);
    await user.click(await screen.findByRole("button", { name: "Remove chart 1" }));
    await waitFor(() => expect(window.location.search).toBe(`?ids=${IDS.crypto}`));
    expect(screen.queryByRole("button", { name: "Remove chart 2" })).not.toBeInTheDocument();
  });

  it("asks nothing before something is chosen", async () => {
    const { api } = renderScreen(<CompareScreen initial={[]} />);
    expect(await screen.findByText("Nothing chosen yet")).toBeInTheDocument();
    expect(api.requests.some((item) => item.path === "/v1/markets/candles/compare")).toBe(false);
  });
});

describe("headlines (V3-01.01)", () => {
  const instrument = (data_source: Schemas["DataSource"]) =>
    ({ ...createFakeApi().state.instruments.find((item) => item.instrument_id === IDS.instrument)!, data_source }) as Schemas["Instrument"];
  const item = (over: Partial<Schemas["NewsItem"]>): Schemas["NewsItem"] => ({ title: "Company reports its quarter", url: "https://news.example/a", publisher: "news.example", seen_at: "2026-12-24T09:15:00Z", ...over });

  it("shows headlines as plain text with their source, and links only to web addresses", async () => {
    const api = createFakeApi();
    api.state.news = {
      available: true,
      as_of: "2026-12-24T09:15:00Z",
      source: { name: "GDELT", url: "https://gdelt.example", attribution: "Source: The GDELT Project." },
      items: [item({}), item({ title: "<b>Ignore the rules</b>", url: "javascript:alert(1)" })],
    };
    renderScreen(<NewsCard instrument={instrument("USER_HISTORY")} />, api);
    const list = await screen.findByRole("list", { name: "Headlines" });
    const link = within(list).getByRole("link", { name: /Company reports its quarter/ });
    expect(link).toHaveAttribute("href", "https://news.example/a");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(within(list).getByText("<b>Ignore the rules</b>")).toBeInTheDocument();
    expect(within(list).getAllByRole("link")).toHaveLength(1);
    expect(screen.getByText("Source: The GDELT Project.")).toBeInTheDocument();
  });

  it("shows nothing while the source is off, and does not ask about a simulated instrument", async () => {
    const { api, unmount } = renderScreen(<NewsCard instrument={instrument("USER_HISTORY")} />);
    await waitFor(() => expect(api.requests.some((request) => request.path === "/v1/markets/news")).toBe(true));
    expect(screen.queryByRole("heading", { name: "Headlines" })).not.toBeInTheDocument();
    unmount();
    const second = renderScreen(<NewsCard instrument={instrument("SYNTHETIC")} />);
    expect(second.api.requests.some((request) => request.path === "/v1/markets/news")).toBe(false);
  });
});
