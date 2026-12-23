import { allocate as allocateDecimal, Decimal, type DecimalInput, type Rounding } from "./decimal";

/** Wire shape of the contract's Money schema. */
export interface MoneyWire {
  amount: string;
  currency: string;
}

/** Minor-unit exponents. Keep in step with aadhi_sdk.money.CURRENCY_EXPONENTS. */
export const CURRENCY_EXPONENTS: Readonly<Record<string, number>> = {
  INR: 2, USD: 2, EUR: 2, GBP: 2, SGD: 2, AED: 2, JPY: 0,
  USDT: 6, USDC: 6, BTC: 8, ETH: 8, SOL: 8, XRP: 6, BNB: 8, MATIC: 8, DOGE: 8, ADA: 6,
};
const DEFAULT_EXPONENT = 8;
const CURRENCY = /^[A-Z0-9]{3,10}$/;

export function currencyExponent(currency: string): number {
  return CURRENCY_EXPONENTS[currency] ?? DEFAULT_EXPONENT;
}

export class CurrencyMismatchError extends Error {
  constructor(a: string, b: string) {
    super(`${a} and ${b} cannot be combined`);
    this.name = "CurrencyMismatchError";
  }
}

/** An exact amount in one currency. */
export class Money {
  readonly amount: Decimal;

  constructor(
    amount: DecimalInput,
    readonly currency: string,
  ) {
    if (!CURRENCY.test(currency)) throw new RangeError(`invalid currency code: ${currency}`);
    this.amount = Decimal.from(amount);
  }

  static fromWire(wire: MoneyWire): Money {
    return new Money(wire.amount, wire.currency);
  }

  static zero(currency: string): Money {
    return new Money(Decimal.ZERO, currency);
  }

  toWire(): MoneyWire {
    return { amount: this.amount.toString(), currency: this.currency };
  }

  toJSON(): MoneyWire {
    return this.toWire();
  }

  private same(other: Money): void {
    if (other.currency !== this.currency) throw new CurrencyMismatchError(this.currency, other.currency);
  }

  add(other: Money): Money {
    this.same(other);
    return new Money(this.amount.add(other.amount), this.currency);
  }

  sub(other: Money): Money {
    this.same(other);
    return new Money(this.amount.sub(other.amount), this.currency);
  }

  /** Multiply by an exact factor (a quantity or a rate). Not rounded. */
  times(factor: DecimalInput): Money {
    return new Money(this.amount.mul(factor), this.currency);
  }

  /** Round to the currency's smallest unit, or to `places` decimal places. */
  round(rounding: Rounding, places: number = currencyExponent(this.currency)): Money {
    return new Money(this.amount.round(places, rounding), this.currency);
  }

  compare(other: Money): -1 | 0 | 1 {
    this.same(other);
    return this.amount.compare(other.amount);
  }

  equals(other: Money): boolean {
    return this.currency === other.currency && this.amount.equals(other.amount);
  }

  allocate(weights: DecimalInput[], places: number = currencyExponent(this.currency)): Money[] {
    return allocateDecimal(this.amount, weights, places).map((share) => new Money(share, this.currency));
  }

  /**
   * Text for display only, for example "₹1,250.50". Grouping uses the locale; the digits
   * come from the exact value, never from a float.
   */
  format(locale = "en-IN"): string {
    const places = Math.max(this.amount.scale, Math.min(currencyExponent(this.currency), 2));
    const text = this.amount.round(places, "HALF_EVEN").abs().toString();
    const [whole = "0", fraction] = text.split(".");
    const grouped = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(BigInt(whole));
    const symbol = SYMBOLS[this.currency];
    const body = fraction ? `${grouped}.${fraction}` : grouped;
    const sign = this.amount.isNegative && !this.amount.isZero ? "-" : "";
    return symbol ? `${sign}${symbol}${body}` : `${sign}${body} ${this.currency}`;
  }
}

const SYMBOLS: Readonly<Record<string, string>> = { INR: "₹", USD: "$", EUR: "€", GBP: "£" };
