// @vitest-environment node
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { brand } from "@/lib/brand";

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : [path];
  });
}

describe("brand in one place (rule 9)", () => {
  const sources = files(join(__dirname, "..", "src")).filter((path) => /\.(tsx?|css)$/.test(path) && !path.endsWith("brand.css"));

  it("has no colour value outside the generated brand file", () => {
    const offenders = sources.filter((path) => /#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(|\boklch\(/.test(readFileSync(path, "utf8")));
    expect(offenders).toEqual([]);
  });

  it("never writes the product name or domain in the code", () => {
    const offenders = sources.filter((path) => {
      const text = readFileSync(path, "utf8");
      return text.includes(brand.productName) || text.includes(brand.domain);
    });
    expect(offenders).toEqual([]);
  });

  it("reads the name, notice and logo paths from the brand file", () => {
    expect(brand.productName.length).toBeGreaterThan(0);
    expect(brand.legalNotice.toLowerCase()).toContain("simulated");
    expect(brand.assets.logo_light).toBe("/brand/aadhi-logo-light.svg");
  });
});
