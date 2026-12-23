/**
 * Exact decimal arithmetic on BigInt.
 *
 * Money, prices and quantities are never JavaScript numbers. A value is an integer
 * coefficient and a scale: 1250.50 is { coefficient: 125050n, scale: 2 }.
 *
 * Behaviour is pinned by packages/sdk/testdata/money_vectors.json, which the Python
 * reference and the Dart implementation also pass.
 */

export type Rounding = "HALF_EVEN" | "HALF_UP" | "DOWN" | "UP" | "FLOOR" | "CEILING";

export const ROUNDING_MODES: readonly Rounding[] = [
  "HALF_EVEN",
  "HALF_UP",
  "DOWN",
  "UP",
  "FLOOR",
  "CEILING",
];

const PLAIN_DECIMAL = /^-?(0|[1-9][0-9]*)(\.[0-9]+)?$/;
const MAX_LENGTH = 40;

export type DecimalInput = Decimal | string | bigint;

function pow10(exponent: number): bigint {
  return 10n ** BigInt(exponent);
}

function abs(value: bigint): bigint {
  return value < 0n ? -value : value;
}

/** Divide two integers and round the exact quotient to an integer. */
function divideRounded(numerator: bigint, denominator: bigint, rounding: Rounding): bigint {
  if (denominator === 0n) throw new RangeError("division by zero");
  if (denominator < 0n) {
    numerator = -numerator;
    denominator = -denominator;
  }
  const negative = numerator < 0n;
  const magnitude = abs(numerator);
  const quotient = magnitude / denominator;
  const remainder = magnitude % denominator;
  if (remainder === 0n) return negative ? -quotient : quotient;
  let roundAwayFromZero: boolean;
  switch (rounding) {
    case "DOWN":
      roundAwayFromZero = false;
      break;
    case "UP":
      roundAwayFromZero = true;
      break;
    case "FLOOR":
      roundAwayFromZero = negative;
      break;
    case "CEILING":
      roundAwayFromZero = !negative;
      break;
    case "HALF_UP":
      roundAwayFromZero = remainder * 2n >= denominator;
      break;
    case "HALF_EVEN": {
      const twice = remainder * 2n;
      roundAwayFromZero = twice > denominator || (twice === denominator && quotient % 2n === 1n);
      break;
    }
  }
  const rounded = roundAwayFromZero ? quotient + 1n : quotient;
  return negative ? -rounded : rounded;
}

export class Decimal {
  private constructor(
    readonly coefficient: bigint,
    readonly scale: number,
  ) {}

  /** Read an exact decimal. JavaScript numbers are refused because they are not exact. */
  static from(value: DecimalInput): Decimal {
    if (value instanceof Decimal) return value;
    if (typeof value === "bigint") return new Decimal(value, 0);
    if (typeof value !== "string") {
      throw new TypeError("floating point is not allowed for money, prices or quantities");
    }
    return Decimal.parse(value);
  }

  static parse(text: string): Decimal {
    if (typeof text !== "string" || text.length > MAX_LENGTH || !PLAIN_DECIMAL.test(text)) {
      throw new RangeError("expected a plain decimal string such as '1250.50'");
    }
    const dot = text.indexOf(".");
    const scale = dot === -1 ? 0 : text.length - dot - 1;
    return new Decimal(BigInt(text.replace(".", "")), scale);
  }

  static isValid(text: unknown): text is string {
    return typeof text === "string" && text.length <= MAX_LENGTH && PLAIN_DECIMAL.test(text);
  }

  static readonly ZERO = new Decimal(0n, 0);

  private static align(a: Decimal, b: Decimal): [bigint, bigint, number] {
    const scale = Math.max(a.scale, b.scale);
    return [a.coefficient * pow10(scale - a.scale), b.coefficient * pow10(scale - b.scale), scale];
  }

  add(other: DecimalInput): Decimal {
    const [a, b, scale] = Decimal.align(this, Decimal.from(other));
    return new Decimal(a + b, scale);
  }

  sub(other: DecimalInput): Decimal {
    const [a, b, scale] = Decimal.align(this, Decimal.from(other));
    return new Decimal(a - b, scale);
  }

  /** Exact product. The scale is the sum of both scales; nothing is rounded. */
  mul(other: DecimalInput): Decimal {
    const b = Decimal.from(other);
    return new Decimal(this.coefficient * b.coefficient, this.scale + b.scale);
  }

  /** Quotient rounded to `places` decimal places with a named rounding mode. */
  div(other: DecimalInput, places: number, rounding: Rounding): Decimal {
    if (!Number.isInteger(places) || places < 0) throw new RangeError("places must not be negative");
    const b = Decimal.from(other);
    // (a / 10^sa) / (b / 10^sb) * 10^places
    const numerator = this.coefficient * pow10(b.scale + places);
    const denominator = b.coefficient * pow10(this.scale);
    return new Decimal(divideRounded(numerator, denominator, rounding), places);
  }

  /** Round to a multiple of `step` (a tick size or lot size). */
  quantizeToStep(step: DecimalInput, rounding: Rounding): Decimal {
    const increment = Decimal.from(step);
    if (increment.coefficient <= 0n) throw new RangeError("step must be positive");
    const numerator = this.coefficient * pow10(increment.scale);
    const denominator = increment.coefficient * pow10(this.scale);
    const units = divideRounded(numerator, denominator, rounding);
    return new Decimal(units * increment.coefficient, increment.scale);
  }

  round(places: number, rounding: Rounding): Decimal {
    return this.div(1n, places, rounding);
  }

  neg(): Decimal {
    return new Decimal(-this.coefficient, this.scale);
  }

  abs(): Decimal {
    return new Decimal(abs(this.coefficient), this.scale);
  }

  compare(other: DecimalInput): -1 | 0 | 1 {
    const [a, b] = Decimal.align(this, Decimal.from(other));
    return a < b ? -1 : a > b ? 1 : 0;
  }

  equals(other: DecimalInput): boolean {
    return this.compare(other) === 0;
  }

  get isZero(): boolean {
    return this.coefficient === 0n;
  }

  get isNegative(): boolean {
    return this.coefficient < 0n;
  }

  /** Plain decimal string: no exponent, scale preserved, no negative zero. */
  toString(): string {
    const negative = this.coefficient < 0n;
    const digits = abs(this.coefficient).toString().padStart(this.scale + 1, "0");
    const whole = digits.slice(0, digits.length - this.scale);
    const fraction = this.scale > 0 ? "." + digits.slice(digits.length - this.scale) : "";
    return (negative ? "-" : "") + whole + fraction;
  }

  toJSON(): string {
    return this.toString();
  }
}

/**
 * Split `amount` in proportion to `weights` without losing or creating a unit of
 * 10^-places. Shares are rounded down and the remainder goes, one unit at a time, to the
 * largest fractional remainders (ties to the earlier share).
 */
export function allocate(amount: DecimalInput, weights: DecimalInput[], places: number): Decimal[] {
  const total = Decimal.from(amount);
  const parts = weights.map((w) => Decimal.from(w));
  if (parts.length === 0 || parts.some((p) => p.isNegative) || parts.every((p) => p.isZero)) {
    throw new RangeError("weights must be non-negative and not all zero");
  }
  if (total.scale > places && total.coefficient % pow10(total.scale - places) !== 0n) {
    throw new RangeError("amount has more decimal places than the allocation unit");
  }
  const unitsSigned =
    total.scale > places
      ? total.coefficient / pow10(total.scale - places)
      : total.coefficient * pow10(places - total.scale);
  const sign = unitsSigned < 0n ? -1n : 1n;
  const units = abs(unitsSigned);
  const weightScale = Math.max(...parts.map((p) => p.scale));
  const scaled = parts.map((p) => p.coefficient * pow10(weightScale - p.scale));
  const weightSum = scaled.reduce((a, b) => a + b, 0n);
  const shares = scaled.map((w) => (units * w) / weightSum);
  const remainders = scaled.map((w) => (units * w) % weightSum);
  let leftover = units - shares.reduce((a, b) => a + b, 0n);
  const order = remainders
    .map((remainder, index) => ({ remainder, index }))
    .sort((a, b) => (a.remainder === b.remainder ? a.index - b.index : a.remainder > b.remainder ? -1 : 1));
  for (const { index } of order) {
    if (leftover === 0n) break;
    shares[index] = (shares[index] as bigint) + 1n;
    leftover -= 1n;
  }
  return shares.map((share) => Decimal.from(sign * share).div(pow10(places), places, "DOWN"));
}
