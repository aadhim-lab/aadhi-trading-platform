// @vitest-environment node
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { Decimal, type Rounding } from "@aadhi/sdk";
import { describe, expect, it } from "vitest";

// The answers the backend's own money type gives, written by packages/sdk/testdata/generate_vectors.py.
const vectors = JSON.parse(
  readFileSync(fileURLToPath(new URL("../../../packages/sdk/testdata/money_vectors.json", import.meta.url)), "utf8"),
) as {
  parse_valid: string[];
  parse_invalid: string[];
  add: [string, string, string][];
  sub: [string, string, string][];
  mul: [string, string, string][];
  compare: [string, string, number][];
  quantize: [string, string, Rounding, string][];
  divide: [string, string, number, Rounding, string][];
};

describe("[AT-07.02] [V3-13.01] the money type of the web app gives the backend's answers", () => {
  it("reads and refuses the same texts", () => {
    expect(vectors.parse_valid.length).toBeGreaterThan(5);
    expect(vectors.parse_valid.map((text) => Decimal.parse(text).toString())).toEqual(vectors.parse_valid);
    expect(vectors.parse_invalid.filter((text) => Decimal.isValid(text))).toEqual([]);
  });

  it("adds, subtracts, multiplies and compares to the last digit", () => {
    expect(vectors.add.length).toBeGreaterThan(40);
    for (const [a, b, result] of vectors.add) expect(Decimal.parse(a).add(b).toString()).toBe(result);
    for (const [a, b, result] of vectors.sub) expect(Decimal.parse(a).sub(b).toString()).toBe(result);
    for (const [a, b, result] of vectors.mul) expect(Decimal.parse(a).mul(b).toString()).toBe(result);
    for (const [a, b, result] of vectors.compare) expect(Decimal.parse(a).compare(b)).toBe(result);
  });

  it("rounds and divides the same way in every mode", () => {
    expect(vectors.quantize.length).toBeGreaterThan(200);
    for (const [value, step, mode, result] of vectors.quantize) {
      expect(Decimal.parse(value).quantizeToStep(step, mode).toString(), `${value} ${step} ${mode}`).toBe(result);
    }
    for (const [a, b, places, mode, result] of vectors.divide) {
      expect(Decimal.parse(a).div(b, places, mode).toString(), `${a}/${b} ${places} ${mode}`).toBe(result);
    }
  });
});
