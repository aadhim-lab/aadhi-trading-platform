import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { allocate, CurrencyMismatchError, Decimal, Money, type Rounding } from "../src/index";

interface Vectors {
  parse_valid: string[];
  parse_invalid: string[];
  add: [string, string, string][];
  sub: [string, string, string][];
  mul: [string, string, string][];
  compare: [string, string, number][];
  quantize: [string, string, Rounding, string][];
  divide: [string, string, number, Rounding, string][];
  allocate: [string, number, string[], string[]][];
}

const vectors = JSON.parse(
  readFileSync(fileURLToPath(new URL("../../testdata/money_vectors.json", import.meta.url)), "utf8"),
) as Vectors;

describe("shared vectors (same file as Python and Dart)", () => {
  it("parses valid decimal strings and prints them unchanged", () => {
    for (const text of vectors.parse_valid) expect(Decimal.parse(text).toString()).toBe(text);
  });
  it("refuses invalid decimal strings", () => {
    for (const text of vectors.parse_invalid) {
      expect(() => Decimal.parse(text), JSON.stringify(text)).toThrow();
      expect(Decimal.isValid(text)).toBe(false);
    }
  });
  it("adds, subtracts and multiplies exactly", () => {
    for (const [a, b, r] of vectors.add) expect(Decimal.parse(a).add(b).toString()).toBe(r);
    for (const [a, b, r] of vectors.sub) expect(Decimal.parse(a).sub(b).toString()).toBe(r);
    for (const [a, b, r] of vectors.mul) expect(Decimal.parse(a).mul(b).toString()).toBe(r);
  });
  it("compares", () => {
    for (const [a, b, r] of vectors.compare) expect(Decimal.parse(a).compare(b)).toBe(r);
  });
  it("rounds to a step in every mode", () => {
    for (const [v, s, m, r] of vectors.quantize) {
      expect(Decimal.parse(v).quantizeToStep(s, m).toString(), `${v} ${s} ${m}`).toBe(r);
    }
  });
  it("divides in every mode", () => {
    for (const [n, d, p, m, r] of vectors.divide) {
      expect(Decimal.parse(n).div(d, p, m).toString(), `${n}/${d} ${p} ${m}`).toBe(r);
    }
  });
  it("allocates without creating or losing a unit", () => {
    for (const [a, p, w, r] of vectors.allocate) {
      const shares = allocate(a, w, p);
      expect(shares.map((s) => s.toString()), `${a} ${w.join(",")}`).toEqual(r);
      expect(shares.reduce((x, y) => x.add(y), Decimal.ZERO).equals(a)).toBe(true);
    }
  });
});

describe("Decimal and Money", () => {
  it("refuses JavaScript numbers", () => {
    expect(() => Decimal.from(1.1 as unknown as string)).toThrow(TypeError);
    expect(() => new Money(10 as unknown as string, "INR")).toThrow(TypeError);
    expect(() => new Money("10", "INR").times(1.5 as unknown as string)).toThrow(TypeError);
  });
  it("does not have floating point error", () => {
    expect(Decimal.parse("0.1").add("0.2").toString()).toBe("0.3");
    expect(new Money("2450.35", "INR").times("15").toWire()).toEqual({ amount: "36755.25", currency: "INR" });
  });
  it("never mixes currencies", () => {
    expect(() => new Money("1", "INR").add(new Money("1", "USD"))).toThrow(CurrencyMismatchError);
    expect(() => new Money("1", "inr")).toThrow(RangeError);
    expect(new Money("1.0", "INR").equals(new Money("1.00", "INR"))).toBe(true);
    expect(new Money("1", "INR").equals(new Money("1", "USD"))).toBe(false);
  });
  it("rounds to the currency's smallest unit and never prints negative zero", () => {
    expect(new Money("1.005", "INR").round("HALF_UP").amount.toString()).toBe("1.01");
    expect(new Money("-0.004", "INR").round("HALF_EVEN").amount.toString()).toBe("0.00");
    expect(new Money("0.123456789", "BTC").round("DOWN").amount.toString()).toBe("0.12345678");
  });
  it("serialises as the contract's Money shape", () => {
    const money = new Money("1250.50", "INR");
    expect(JSON.stringify({ price: money })).toBe('{"price":{"amount":"1250.50","currency":"INR"}}');
    expect(Money.fromWire(money.toWire()).equals(money)).toBe(true);
  });
  it("formats for display from the exact value", () => {
    expect(new Money("1250.5", "INR").format()).toBe("₹1,250.50");
    expect(new Money("-123456789.10", "INR").format()).toBe("-₹12,34,56,789.10");
    expect(new Money("0.00012345", "BTC").format()).toBe("0.00012345 BTC");
    expect(new Money("9007199254740993.01", "USD").format("en-US")).toBe("$9,007,199,254,740,993.01");
  });
  it("splits money exactly", () => {
    const shares = new Money("100.00", "INR").allocate(["1", "1", "1"]);
    expect(shares.map((s) => s.amount.toString())).toEqual(["33.34", "33.33", "33.33"]);
    expect(() => new Money("1.001", "INR").allocate(["1", "1"])).toThrow(RangeError);
  });
});
