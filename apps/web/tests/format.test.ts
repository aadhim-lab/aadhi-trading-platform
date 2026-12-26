// @vitest-environment node
import { describe, expect, it } from "vitest";
import { humanize } from "@/lib/copy";
import { formatAge, formatIndianDateTime, formatMoney, formatQuantity, formatSignedMoney, isPositiveDecimal } from "@/lib/format";
import { safeNext } from "@/features/sign-in";

describe("the time of a trade in a file", () => {
  it("is Indian time wherever the reader is", () => {
    expect(formatIndianDateTime("2026-11-02T18:30:00Z")).toContain("03 Nov 2026");
  });
});

describe("exact display of money and quantities (rule 4)", () => {
  it("formats amounts from the decimal string, beyond what a float can hold", () => {
    expect(formatMoney({ amount: "9007199254740993.10", currency: "INR" })).toBe("₹9,00,71,99,25,47,40,993.10");
    expect(formatMoney({ amount: "0.00000001", currency: "BTC" })).toBe("0.00000001 BTC");
  });

  it("drops zeros that say nothing and never a digit that does", () => {
    expect(formatMoney({ amount: "999990.060", currency: "INR" })).toBe("₹9,99,990.06");
    expect(formatMoney({ amount: "999990.061", currency: "INR" })).toBe("₹9,99,990.061");
    expect(formatMoney({ amount: "100", currency: "INR" })).toBe("₹100.00");
    expect(formatMoney({ amount: "0.000", currency: "INR" })).toBe("₹0.00");
  });

  it("shows an endless average to eight decimals", () => {
    expect(formatMoney({ amount: "17182346.28571428571428571428571429", currency: "INR" })).toBe("₹1,71,82,346.28571429");
  });

  it("prints the sign of a profit or loss, so colour is never the only cue (V3-03.15)", () => {
    expect(formatSignedMoney({ amount: "120.5", currency: "INR" })).toEqual({ text: "+₹120.50", sign: "gain" });
    expect(formatSignedMoney({ amount: "-45.10", currency: "INR" })).toEqual({ text: "\u2212₹45.10", sign: "loss" });
    expect(formatSignedMoney({ amount: "0.00", currency: "INR" })).toEqual({ text: "₹0.00", sign: "flat" });
  });

  it("keeps every digit of a quantity", () => {
    expect(formatQuantity("1234567.000100")).toBe("12,34,567.000100");
    expect(formatQuantity("-0.5")).toBe("\u22120.5");
  });

  it("accepts only plain positive decimals as an amount to send", () => {
    expect(["1000000", "0.5", "10.00"].every(isPositiveDecimal)).toBe(true);
    expect(["", "0", "0.00", "-5", "1e6", "1,000", "abc", ".5", "01"].some(isPositiveDecimal)).toBe(false);
  });

  it("describes age and reason codes in words", () => {
    const now = Date.parse("2026-12-24T10:00:00Z");
    expect(formatAge("2026-12-24T09:59:58Z", now)).toBe("just now");
    expect(formatAge("2026-12-24T09:56:00Z", now)).toBe("4 min ago");
    expect(humanize("COST_EXCEEDS_EDGE")).toBe("Cost exceeds edge");
  });

  it("only returns to a path on this site after sign-in", () => {
    expect(safeNext("/risk")).toBe("/risk");
    for (const bad of ["//evil.example", "https://evil.example", "/\\evil.example", "", null, undefined]) {
      expect(safeNext(bad)).toBe("/");
    }
  });
});
