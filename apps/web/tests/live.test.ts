import type { Schemas } from "@aadhi/contracts";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { connectLive, type Changes } from "@/lib/live";

const T0 = "2026-12-24T09:15:00Z";
const ACCOUNT = "acc_01jg2m4t6y8a0c2e4g6j8m0p2r";
const OTHER = "acc_01jg2m4t6y8a0c2e4g6j8m0p2s";

class FakeSocket {
  static all: FakeSocket[] = [];
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;
  closed = false;
  sent: unknown[] = [];
  constructor(readonly url: string) {
    FakeSocket.all.push(this);
  }
  send(data: unknown) {
    this.sent.push(data);
  }
  close() {
    this.closed = true;
  }
  say(message: Partial<Schemas["StreamMessage"]>) {
    this.onmessage?.({ data: JSON.stringify({ at: T0, simulated: true, ...message }) });
  }
  end(code: number) {
    this.onclose?.({ code });
  }
}

let stop: () => void = () => undefined;
const ticket = vi.fn<() => Promise<string>>();
const onSignedOut = vi.fn();
const onChanges = vi.fn<(changes: Changes) => void>();

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(Math, "random").mockReturnValue(1);
  vi.stubGlobal("WebSocket", FakeSocket);
  FakeSocket.all = [];
  let count = 0;
  ticket.mockReset().mockImplementation(() => Promise.resolve(`ticket ${++count}`));
  onSignedOut.mockReset();
  onChanges.mockReset();
});
afterEach(() => {
  stop();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function start(): Promise<void> {
  stop = connectLive({ ticket, onSignedOut, onChanges, signedOut: (error) => error === "signed out" });
  await vi.advanceTimersByTimeAsync(0);
}

describe("live updates (V3-04.10)", () => {
  it("opens on this address with a ticket, gathers a burst and names what to fetch", async () => {
    await start();
    const socket = FakeSocket.all[0]!;
    expect(socket.url).toBe(`ws://${window.location.host}/v1/stream?ticket=ticket%201`);
    socket.say({ kind: "CHANGED", topic: "orders", account_id: ACCOUNT });
    socket.say({ kind: "CHANGED", topic: "bots", account_id: null });
    socket.say({ kind: "HEARTBEAT" });
    await vi.advanceTimersByTimeAsync(300);
    expect(onChanges).toHaveBeenCalledTimes(1);
    const changes = onChanges.mock.calls[0]![0];
    expect(changes.covers(["orders", ACCOUNT])).toBe(true);
    expect(changes.covers(["orders", OTHER])).toBe(false);
    expect(changes.covers(["order", "ord_1"])).toBe(true);
    expect(changes.covers(["bots", OTHER])).toBe(true);
    expect(changes.covers(["portfolio", ACCOUNT])).toBe(false);
    // What takes nine reads on the server is not read again for every event of a run.
    expect(changes.covers(["next-steps", ACCOUNT], 14_000)).toBe(false);
    expect(changes.covers(["next-steps", ACCOUNT], 16_000)).toBe(true);
    expect(socket.sent).toEqual([]);
  });

  it("fetches every live list on READY, but not what the connection never speaks of", async () => {
    await start();
    FakeSocket.all[0]!.say({ kind: "READY" });
    await vi.advanceTimersByTimeAsync(300);
    const changes = onChanges.mock.calls[0]![0];
    expect(changes.covers(["portfolio", ACCOUNT])).toBe(true);
    expect(changes.covers(["quotes", []])).toBe(false);
  });

  it("ignores a heartbeat, an unknown topic and text it cannot read", async () => {
    await start();
    const socket = FakeSocket.all[0]!;
    socket.say({ kind: "HEARTBEAT" });
    socket.say({ kind: "CHANGED", topic: "weather" as Schemas["StreamTopic"] });
    socket.onmessage?.({ data: "{" });
    socket.onmessage?.({ data: "null" });
    await vi.advanceTimersByTimeAsync(300);
    expect(onChanges).not.toHaveBeenCalled();
  });

  it("comes back with a new ticket after growing pauses", async () => {
    await start();
    FakeSocket.all[0]!.end(1012);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(FakeSocket.all[1]!.url).toContain("ticket%202");
    FakeSocket.all[1]!.end(1006);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(FakeSocket.all).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(FakeSocket.all).toHaveLength(3);
  });

  it("starts with a short pause again after a connection that lasted", async () => {
    await start();
    FakeSocket.all[0]!.end(1006);
    await vi.advanceTimersByTimeAsync(1_000);
    FakeSocket.all[1]!.say({ kind: "READY" });
    await vi.advanceTimersByTimeAsync(40_000);
    FakeSocket.all[1]!.end(1012);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(FakeSocket.all).toHaveLength(3);
  });

  it("replaces a connection that went silent", async () => {
    await start();
    FakeSocket.all[0]!.say({ kind: "READY" });
    await vi.advanceTimersByTimeAsync(50_000);
    expect(FakeSocket.all[0]!.closed).toBe(true);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(FakeSocket.all).toHaveLength(2);
  });

  it("waits a full minute when there are too many connections", async () => {
    await start();
    FakeSocket.all[0]!.end(4429);
    await vi.advanceTimersByTimeAsync(59_000);
    expect(FakeSocket.all).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(FakeSocket.all).toHaveLength(2);
  });

  it("stops when a new ticket is refused because the person is signed out", async () => {
    await start();
    ticket.mockRejectedValue("signed out");
    FakeSocket.all[0]!.end(4401);
    await vi.advanceTimersByTimeAsync(120_000);
    expect(onSignedOut).toHaveBeenCalledTimes(1);
    expect(FakeSocket.all).toHaveLength(1);
  });

  it("keeps trying when no ticket can be fetched", async () => {
    ticket.mockRejectedValueOnce(new Error("no connection"));
    await start();
    expect(FakeSocket.all).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(FakeSocket.all).toHaveLength(1);
  });

  it("closes for good when the screen goes away", async () => {
    await start();
    stop();
    expect(FakeSocket.all[0]!.closed).toBe(true);
    await vi.advanceTimersByTimeAsync(120_000);
    expect(FakeSocket.all).toHaveLength(1);
  });
});
