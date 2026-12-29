import { Decimal, Money, type MoneyWire } from "@aadhi/sdk";

export type Sign = "gain" | "loss" | "flat";

export function signOf(amount: Decimal): Sign {
  if (amount.isZero) return "flat";
  return amount.isNegative ? "loss" : "gain";
}

/** An average can have endless decimals. Beyond the eighth none is worth reading. */
const MOST_PLACES = 8;

/** The same amount without zeros after the second decimal: "10.060" is "10.06", "10.061" stays. */
function tidy(money: Money): Money {
  const places = money.amount.toString().split(".")[1]?.length ?? 0;
  const shown = places > MOST_PLACES ? money.round("HALF_EVEN", MOST_PLACES) : money;
  return new Money(Decimal.from(shown.amount.toString().replace(/(\.\d\d\d*?)0+$/, "$1")), shown.currency);
}

/** "₹1,250.50". Digits come from the exact decimal string, never from a float, to at most eight decimals. */
export function formatMoney(wire: MoneyWire, locale?: string): string {
  return tidy(Money.fromWire(wire)).format(locale);
}

/**
 * A profit or loss amount with an explicit sign, so it never relies on colour:
 * "+₹120.00", "−₹45.10", "₹0.00".
 */
export function formatSignedMoney(wire: MoneyWire, locale?: string): { text: string; sign: Sign } {
  const money = tidy(Money.fromWire(wire));
  const sign = signOf(money.amount);
  const body = new Money(money.amount.abs(), money.currency).format(locale);
  const prefix = sign === "gain" ? "+" : sign === "loss" ? "\u2212" : "";
  return { text: `${prefix}${body}`, sign };
}

/** A quantity as the exact decimal the server sent, with grouping only on the whole part. */
export function formatQuantity(value: string, locale = "en-IN"): string {
  const decimal = Decimal.from(value);
  const [whole = "0", fraction] = decimal.abs().toString().split(".");
  const grouped = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(BigInt(whole));
  const sign = decimal.isNegative && !decimal.isZero ? "\u2212" : "";
  return fraction ? `${sign}${grouped}.${fraction}` : `${sign}${grouped}`;
}

/**
 * A quote with a price in it. For an instrument nobody sends prices for, the server answers
 * with an empty quote dated 1970, which has no age worth showing.
 */
export function priced<Quote extends { last?: string | null; bid?: string | null; ask?: string | null }>(quote: Quote | undefined): Quote | undefined {
  return quote && (quote.last || quote.bid || quote.ask) ? quote : undefined;
}

/** True when the text is a plain positive decimal the API accepts, like "100000" or "0.5". */
export function isPositiveDecimal(text: string): boolean {
  if (!/^(0|[1-9][0-9]*)(\.[0-9]+)?$/.test(text)) return false;
  return !Decimal.from(text).isZero;
}

const DATE_TIME_PARTS = {
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
  timeZoneName: "short",
} as const;
const DATE_TIME = new Intl.DateTimeFormat("en-IN", DATE_TIME_PARTS);
const INDIAN_DATE_TIME = new Intl.DateTimeFormat("en-IN", { ...DATE_TIME_PARTS, timeZone: "Asia/Kolkata" });

export function formatDateTime(iso: string): string {
  return DATE_TIME.format(new Date(iso));
}

/** In Indian time wherever the reader is: the day of a trade on an Indian exchange. */
export function formatIndianDateTime(iso: string): string {
  return INDIAN_DATE_TIME.format(new Date(iso));
}

const INDIAN_DATE = new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", year: "numeric", timeZone: "Asia/Kolkata" });

/** The Indian calendar day of a moment, wherever the reader is. */
export function formatIndianDate(iso: string): string {
  return INDIAN_DATE.format(new Date(iso));
}

/** How long something was held: "45 min", "3 h 5 min", "12 days". */
export function formatHeld(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "Not known";
  if (seconds < 60) return "under 1 min";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  if (seconds < 86_400) return minutes % 60 ? `${Math.floor(minutes / 60)} h ${minutes % 60} min` : `${minutes / 60} h`;
  const days = Math.round(seconds / 86_400);
  return days === 1 ? "1 day" : `${days} days`;
}

/** "just now", "12 s ago", "4 min ago", "3 h ago", "2 d ago". */
export function formatAge(iso: string, now: number): string {
  const seconds = Math.max(0, Math.floor((now - new Date(iso).getTime()) / 1000));
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds} s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return `${Math.floor(seconds / 86400)} d ago`;
}

/** A long ID or hash shortened for a table cell; the full value stays in the title. */
export function shorten(value: string, head = 10, tail = 6): string {
  return value.length <= head + tail + 1 ? value : `${value.slice(0, head)}…${value.slice(-tail)}`;
}

/** What a person typed as a number, without grouping commas or spaces. */
export function plainDecimal(text: string): string {
  return text.replaceAll(/[,\s]/g, "");
}

/** True when `value` is a whole number of `step`s. Exact, never through a float. */
export function isMultipleOf(value: string, step: string): boolean {
  return Decimal.from(value).quantizeToStep(step, "DOWN").equals(value);
}

/** A limit or an observed value from a risk check: a number grouped for reading, or the text as sent. */
export function formatFact(value: string | null | undefined): string {
  if (value === null || value === undefined) return "not known";
  return /^-?\d+(\.\d+)?$/.test(value) ? formatQuantity(value) : value;
}

/** "12.5%" or "−3%", from the exact text sent, without zeros that say nothing. */
export function formatPercent(value: string): string {
  return `${formatQuantity(value.includes(".") ? value.replace(/\.?0+$/, "") : value)}%`;
}

const DAY = new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" });

/** A calendar day such as "2026-07-15", the same day wherever it is read. */
export function formatDay(day: string): string {
  return DAY.format(new Date(`${day}T00:00:00Z`));
}

/** Only a web address becomes a link. Anything else a third party sends stays text. */
export function webAddress(url: string): string | null {
  try {
    const { protocol, href } = new URL(url);
    return protocol === "https:" || protocol === "http:" ? href : null;
  } catch {
    return null;
  }
}

const two = (value: number) => String(value).padStart(2, "0");

/** A moment as a date-and-time input wants it: local time, to the second. */
export function toLocalInput(date: Date): string {
  return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}T${two(date.getHours())}:${two(date.getMinutes())}:${two(date.getSeconds())}`;
}

/** What a date-and-time input holds, as a timestamp. Null while it is not a complete moment. */
export function fromLocalInput(text: string): string | null {
  const date = new Date(text);
  return text === "" || Number.isNaN(date.getTime()) ? null : date.toISOString();
}
