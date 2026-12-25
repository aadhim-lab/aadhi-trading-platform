import type { Schemas } from "@aadhi/contracts";

type QuoteList = Schemas["QuoteList"];

/** The most the service takes. A longer wait is reported as this much, not left out. */
const LONGEST_MS = 600_000;

/**
 * How old the oldest current price of a real market was when the service answered, in
 * milliseconds. Both moments are the service's, so the clock of this device plays no part.
 * Null when there is no such price: simulated and stale prices do not count.
 */
export function ageWhenServed(answer: QuoteList): number | null {
  const served = Date.parse(answer.served_at ?? "");
  const ages = answer.items
    .filter((quote) => quote.data_source !== "SYNTHETIC" && !quote.stale)
    .map((quote) => Math.max(served - Date.parse(quote.as_of), 0))
    .filter((age) => !Number.isNaN(age));
  return ages.length > 0 ? Math.max(...ages) : null;
}

/**
 * Measures how old a price is when it appears on this screen (V3-17.08): its age when the
 * service answered, plus the time from sending the request until the answer was drawn. The
 * number goes with the next request for prices, once. It says nothing about the person.
 * While the page is hidden nothing is drawn, so such an answer is not measured.
 */
export class ScreenLag {
  #sentAt: number | null = null;
  #age: number | null = null;
  #ready: number | null = null;

  readonly #onVisibility = () => {
    if (document.hidden) this.stop();
  };

  /** Starts a request. Returns what the one before it measured, for the service to count. */
  sending(): number | undefined {
    const measured = this.#ready ?? undefined;
    this.#ready = null;
    this.stop();
    if (!document.hidden) {
      this.#sentAt = performance.now();
      document.addEventListener("visibilitychange", this.#onVisibility);
    }
    return measured;
  }

  arrived(answers: readonly QuoteList[]): void {
    if (this.#sentAt === null) return;
    const ages = answers.map(ageWhenServed).filter((age) => age !== null);
    if (ages.length === 0) this.stop();
    else this.#age = Math.max(...ages);
  }

  /** Call when the answer is part of the page. Returns a function that calls it off. */
  drawn(): () => void {
    if (this.#age === null) return () => {};
    // The first frame may still be the one being prepared. By the second, the first was shown.
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => {
        if (this.#sentAt !== null && this.#age !== null) {
          this.#ready = Math.min(Math.ceil(this.#age + performance.now() - this.#sentAt), LONGEST_MS);
        }
        this.stop();
      });
    });
    return () => cancelAnimationFrame(frame);
  }

  /** Gives up on the answer that is being measured. */
  stop(): void {
    this.#sentAt = null;
    this.#age = null;
    document.removeEventListener("visibilitychange", this.#onVisibility);
  }
}
