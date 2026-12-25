import type { Schemas } from "@aadhi/contracts";
import { act, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useQuotes } from "@/lib/queries";
import { ScreenLag, ageWhenServed } from "@/lib/screen-lag";
import { IDS, createFakeApi, type FakeApi } from "./support/fake-api";
import { renderScreen } from "./support/render";

const SERVED = "2026-12-24T09:15:10.000Z";

function quote(over: Partial<Schemas["Quote"]> = {}): Schemas["Quote"] {
  return {
    instrument_id: IDS.instrument,
    last: "2950.00",
    currency: "INR",
    as_of: "2026-12-24T09:15:09.250Z",
    received_at: SERVED,
    stale: false,
    data_source: "EXCHANGE_PUBLIC_INTERNAL",
    sequence: 1,
    ...over,
  } as Schemas["Quote"];
}
const answer = (...items: Schemas["Quote"][]): Schemas["QuoteList"] => ({ items, served_at: SERVED });

let hidden = false;
function hide(value: boolean) {
  hidden = value;
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  vi.useFakeTimers();
  hidden = false;
  vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("the age of a price when the service answered (V3-17.08)", () => {
  it("is that of the oldest current price of a real market", () => {
    expect(ageWhenServed(answer(quote(), quote({ as_of: "2026-12-24T09:15:08Z" })))).toBe(2000);
  });

  it("leaves out simulated and stale prices, and is nothing without another", () => {
    const old = "2026-12-24T09:00:00Z";
    const others = [quote({ data_source: "SYNTHETIC", as_of: old }), quote({ stale: true, as_of: old })];
    expect(ageWhenServed(answer(quote(), ...others))).toBe(750);
    expect(ageWhenServed(answer(...others))).toBeNull();
    expect(ageWhenServed({ items: [quote()] })).toBeNull();
  });

  it("is never below zero", () => {
    expect(ageWhenServed(answer(quote({ as_of: "2026-12-24T09:15:11Z" })))).toBe(0);
  });
});

describe("the age of a price on the screen (V3-17.08)", () => {
  /** One request that takes 300 ms, drawn at once. */
  function one(lag: ScreenLag, during: () => void = () => {}, list = answer(quote())) {
    lag.sending();
    vi.advanceTimersByTime(300);
    during();
    lag.arrived([list]);
    lag.drawn();
    vi.advanceTimersByTime(50);
  }

  it("adds the time from the request until it was drawn, and gives it once", () => {
    const lag = new ScreenLag();
    one(lag);
    const measured = lag.sending()!;
    // 750 ms old when it left, 300 ms on the way, and up to two frames to draw.
    expect(measured).toBeGreaterThan(1050);
    expect(measured).toBeLessThanOrEqual(1050 + 34);
    expect(Number.isInteger(measured)).toBe(true);
    expect(lag.sending()).toBeUndefined();
  });

  it("takes the oldest price when the list needed several requests", () => {
    const lag = new ScreenLag();
    lag.sending();
    lag.arrived([answer(quote()), answer(quote({ as_of: "2026-12-24T09:15:05Z" }))]);
    lag.drawn();
    vi.advanceTimersByTime(50);
    expect(lag.sending()).toBeGreaterThanOrEqual(5000);
  });

  it("measures nothing when the page was hidden at any moment in between", () => {
    const lag = new ScreenLag();
    one(lag, () => {
      hide(true);
      hide(false);
    });
    expect(lag.sending()).toBeUndefined();
    hide(true);
    one(lag);
    hide(false);
    expect(lag.sending()).toBeUndefined();
  });

  it("measures nothing without a real price, and reports at most what the service takes", () => {
    const lag = new ScreenLag();
    one(lag, undefined, answer(quote({ data_source: "SYNTHETIC" })));
    expect(lag.sending()).toBeUndefined();
    one(lag, undefined, answer(quote({ as_of: "2026-12-24T08:15:00Z" })));
    expect(lag.sending()).toBe(600_000);
  });
});

describe("requests for prices (V3-17.08)", () => {
  function Prices() {
    const quotes = useQuotes([IDS.instrument]);
    return <p>{quotes.data?.[0]?.last ?? "None"}</p>;
  }
  const asked = (api: FakeApi) => api.requests.filter((item) => item.path === "/v1/markets/quotes").map((item) => item.query.get("screen_lag_ms"));

  function market(over: Partial<Schemas["Quote"]> = {}): FakeApi {
    const api = createFakeApi();
    api.state.quotes = [quote(over)];
    api.state.servedAt = SERVED;
    return api;
  }

  it("carry the age of the prices before, also when no price changed, without asking more often", async () => {
    const api = market();
    renderScreen(<Prices />, api);
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    expect(screen.getByText("2950.00")).toBeInTheDocument();
    expect(asked(api)).toEqual([null]);
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    const [, second, third, ...more] = asked(api);
    expect(more).toHaveLength(0);
    for (const sent of [second, third]) {
      expect(Number(sent)).toBeGreaterThanOrEqual(750);
      expect(Number(sent)).toBeLessThan(1_000);
    }
  });

  it("carry nothing with simulated prices", async () => {
    const api = market({ data_source: "SYNTHETIC" });
    renderScreen(<Prices />, api);
    await act(() => vi.advanceTimersByTimeAsync(11_000));
    expect(asked(api)).toEqual([null, null, null]);
  });
});
