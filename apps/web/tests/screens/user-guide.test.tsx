import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { NAV } from "@/components/shell/nav";
import { UserGuideScreen } from "@/features/user-guide";
import { copy } from "@/lib/copy";
import { parseGuide, type GuideBlock } from "@/lib/guide";

const root = path.resolve(__dirname, "../../../..");
const guide = parseGuide(readFileSync(path.join(root, "docs/user-guide.md"), "utf8"));

function bold(blocks: readonly GuideBlock[]): string[] {
  return blocks.flatMap((block) => ("items" in block ? block.items.flat() : block.text)).filter((part) => part.bold).map((part) => part.text);
}

describe("the user guide", () => {
  it("shows every section of docs/user-guide.md, with a way to each", () => {
    render(<UserGuideScreen />);
    expect(guide.sections.length).toBeGreaterThan(5);
    const contents = within(screen.getByRole("navigation", { name: "In this guide" }));
    for (const section of guide.sections) {
      expect(screen.getByRole("heading", { level: 2, name: section.title })).toBeInTheDocument();
      expect(contents.getByRole("link", { name: section.title })).toHaveAttribute("href", `#${section.id}`);
      expect(document.getElementById(section.id)).not.toBeNull();
    }
  });

  it("says first that the money is simulated and that nothing promises a profit", () => {
    const intro = guide.intro.flatMap((block) => ("text" in block ? block.text : [])).map((part) => part.text).join("");
    expect(intro).toContain("All money here is simulated.");
    expect(intro).toContain("No bot, strategy or test can promise a profit.");
  });

  it("is in the navigation", () => {
    expect(NAV.find((item) => item.href === "/guide")?.label).toBe(copy.userGuide);
  });

  it("names only sections that exist", () => {
    const places = guide.sections.find((section) => section.title === "Where to find things")!;
    const labels = NAV.map((item) => item.label);
    const named = bold(places.blocks).filter((name) => name !== copy.more);
    expect(named.length).toBeGreaterThan(8);
    expect(named.filter((name) => !labels.includes(name))).toEqual([]);
  });

  it("names only buttons and headings that the app shows", () => {
    const src = path.join(root, "apps/web/src");
    const code = readdirSync(src, { recursive: true, encoding: "utf8" })
      .filter((file) => /\.tsx?$/.test(file) && !file.endsWith("user-guide.tsx"))
      .map((file) => readFileSync(path.join(src, file), "utf8"))
      .join("\n");
    const steps = guide.sections.filter((section) => ["The easy way: guided start", "Your own strategy"].includes(section.title));
    expect(steps).toHaveLength(2);
    expect(bold(steps.flatMap((section) => section.blocks)).filter((name) => !code.includes(name))).toEqual([]);
  });

  it("refuses Markdown that the apps would show as raw signs", () => {
    for (const line of ["| a | b |", "[a](b)", "> a", "`a`", "  - a", "**a"]) expect(() => parseGuide(line)).toThrow();
  });
});
