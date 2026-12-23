// Turns packages/brand into what the web app serves: colour variables and logo files.
// The brand file is the only source of the name, colours, logo and domain (ADR 0010), so
// nothing written here is committed.
import { cpSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const web = join(dirname(fileURLToPath(import.meta.url)), "..");
const brandDir = join(web, "..", "..", "packages", "brand");
const brand = JSON.parse(readFileSync(join(brandDir, "brand.json"), "utf8"));

const HEX = /^#[0-9a-fA-F]{6}$/;
const lines = Object.entries(brand.colors).map(([name, value]) => {
  if (!HEX.test(value)) throw new Error(`brand colour ${name} is not a six-digit hex value`);
  return `  --brand-${name.replaceAll("_", "-")}: ${value};`;
});
mkdirSync(join(web, "src", "styles"), { recursive: true });
writeFileSync(
  join(web, "src", "styles", "brand.css"),
  `/* Generated from packages/brand/brand.json. Do not edit. */\n:root {\n${lines.join("\n")}\n}\n`,
);

const out = join(web, "public", "brand");
rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });
for (const path of Object.values(brand.logos)) {
  const target = join(out, path.replace(/^assets\//, ""));
  mkdirSync(dirname(target), { recursive: true });
  cpSync(join(brandDir, path), target);
}
