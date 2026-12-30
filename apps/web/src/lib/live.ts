import type { Schemas } from "@aadhi/contracts";

type Topic = Schemas["StreamTopic"];
type Message = Schemas["StreamMessage"];

/** The server says something at least every 20 seconds. Longer silence is a dead connection. */
const SILENCE_MS = 50_000;
const FIRST_PAUSE_MS = 1_000;
const LONGEST_PAUSE_MS = 60_000;
/** A connection that lasted this long was sound, so the pauses start small again. */
const SOUND_MS = 30_000;
/** Changes come in bursts: one order is several events. They are fetched together. */
const GATHER_MS = 250;
const TOO_MANY = 4429;

/** The lists each topic is about, by the first part of their query key. */
const LISTS: Record<Topic, readonly string[]> = {
  orders: ["orders", "order", "order-history", "decision-timeline"],
  fills: ["orders", "order", "order-history", "decision-timeline", "cost-summary", "cost-reports"],
  portfolio: ["portfolio", "positions", "ledger", "order-books", "risk-status", "risk-pauses", "settlements", "statements", "outside-activity", "fx-rates"],
  risk: ["risk-status", "risk-pauses", "risk-policy", "risk-events", "halts", "mandates", "next-steps"],
  bots: ["bots", "bot", "next-steps"],
  alerts: ["alerts", "price-alerts"],
};
/** Reads nine parts of the server at once, so a run of events asks for it once. Its own timer catches the rest. */
const SLOW_LIST = "next-steps";
const SLOW_MS = 15_000;
const EVERY_LIST: ReadonlySet<string> = new Set(Object.values(LISTS).flat());

/** What to fetch again: all of it, or lists by name with the accounts concerned (null for every account). */
export class Changes {
  private all = false;
  private readonly lists = new Map<string, Set<string | null>>();

  add(message: Message): void {
    if (message.kind === "READY") this.all = true;
    if (message.kind !== "CHANGED" || !message.topic) return;
    // A topic added after this page was loaded names no list here.
    for (const list of LISTS[message.topic] ?? []) {
      const accounts = this.lists.get(list) ?? new Set();
      accounts.add(message.account_id ?? null);
      this.lists.set(list, accounts);
    }
  }

  get empty(): boolean {
    return !this.all && this.lists.size === 0;
  }

  /** `age` is how long ago the list was last read, in milliseconds. */
  covers(key: readonly unknown[], age = Infinity): boolean {
    const list = key[0];
    if (typeof list !== "string" || (list === SLOW_LIST && age < SLOW_MS)) return false;
    if (this.all) return EVERY_LIST.has(list);
    const accounts = this.lists.get(list);
    if (!accounts) return false;
    const account = key.find((part): part is string => typeof part === "string" && part.startsWith("acc_"));
    return accounts.has(null) || account === undefined || accounts.has(account);
  }
}

function read(data: unknown): Message | null {
  if (typeof data !== "string") return null;
  try {
    const value: unknown = JSON.parse(data);
    return typeof value === "object" && value !== null && "kind" in value ? (value as Message) : null;
  } catch {
    return null;
  }
}

export interface LiveOptions {
  /** Fetches a one-time ticket. */
  ticket: () => Promise<string>;
  /** True when a failed ticket means the person is signed out, so trying again is pointless. */
  signedOut: (error: unknown) => boolean;
  onSignedOut: () => void;
  onChanges: (changes: Changes) => void;
}

/**
 * Keeps one connection open that says what changed. It carries no figures: the screens
 * fetch those themselves, and go on doing so on a timer while there is no connection.
 * Returns the function that ends it.
 */
export function connectLive({ ticket, signedOut, onSignedOut, onChanges }: LiveOptions): () => void {
  let ended = false;
  let failures = 0;
  let socket: WebSocket | null = null;
  let openedAt: number | null = null;
  let retry: ReturnType<typeof setTimeout> | undefined;
  let silence: ReturnType<typeof setTimeout> | undefined;
  let gather: ReturnType<typeof setTimeout> | undefined;
  let changes = new Changes();

  function again(longest = false): void {
    if (ended) return;
    clearTimeout(silence);
    if (openedAt !== null && Date.now() - openedAt >= SOUND_MS) failures = 0;
    openedAt = null;
    const pause = longest ? LONGEST_PAUSE_MS : Math.min(FIRST_PAUSE_MS * 2 ** failures, LONGEST_PAUSE_MS);
    failures += 1;
    // Random, so that everybody does not come back at the same moment after a restart.
    clearTimeout(retry);
    retry = setTimeout(() => void open(), pause / 2 + Math.random() * (pause / 2));
  }

  function drop(): void {
    const old = socket;
    socket = null;
    old?.close();
    again();
  }

  function heard(): void {
    clearTimeout(silence);
    silence = setTimeout(drop, SILENCE_MS);
  }

  function flush(): void {
    gather = undefined;
    const found = changes;
    changes = new Changes();
    onChanges(found);
  }

  async function open(): Promise<void> {
    let value: string;
    try {
      value = await ticket();
    } catch (error) {
      if (ended) return;
      if (signedOut(error)) onSignedOut();
      else again();
      return;
    }
    if (ended) return;
    const { protocol, host } = window.location;
    const current = new WebSocket(`${protocol === "https:" ? "wss" : "ws"}://${host}/v1/stream?ticket=${encodeURIComponent(value)}`);
    socket = current;
    heard();
    current.onmessage = (event: MessageEvent<unknown>) => {
      if (socket !== current) return;
      heard();
      const message = read(event.data);
      if (!message) return;
      if (message.kind === "READY") openedAt ??= Date.now();
      changes.add(message);
      if (!changes.empty) gather ??= setTimeout(flush, GATHER_MS);
    };
    current.onclose = (event) => {
      if (socket !== current) return;
      socket = null;
      // After 4401 the next ticket decides: it is refused if the person is signed out.
      again(event.code === TOO_MANY);
    };
  }

  void open();
  return () => {
    ended = true;
    clearTimeout(retry);
    clearTimeout(silence);
    clearTimeout(gather);
    socket?.close();
    socket = null;
  };
}
