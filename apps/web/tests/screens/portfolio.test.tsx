import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { PortfolioScreen, ledgerAccountName } from "@/features/portfolio";
import { absenceSentences } from "@/features/portfolio-summary";
import { brand } from "@/lib/brand";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

function showImported() {
  const api = createFakeApi();
  // The imported account is the only one, so it is the one shown.
  api.state.accounts = api.state.accounts.filter((account) => account.account_id === IDS.imported);
  return renderScreen(<PortfolioScreen />, api);
}

describe("portfolio screen", () => {
  it("shows a paper account's summary and positions as exact, simulated figures (rule 7)", async () => {
    renderScreen(<PortfolioScreen />);
    expect(await screen.findByText("₹10,12,345.60")).toBeInTheDocument();
    const summary = screen.getByRole("heading", { name: "Summary" }).closest("section")!;
    expect(within(summary).getByText(brand.simulatedLabel)).toBeInTheDocument();
    const positions = await screen.findByRole("table", { name: "Positions" });
    expect(within(positions).getByText("₹2,941.25")).toBeInTheDocument();
    expect(within(positions).getByText("₹2,00,613.60")).toBeInTheDocument();
    expect(within(positions).getByText(/\+₹608\.60/)).toHaveTextContent("(gain)");
    expect(within(positions).getByText(brand.simulatedLabel)).toBeInTheDocument();
  });

  it("shows cost and realised figures, not equity, when an imported account cannot be valued", async () => {
    showImported();
    const summary = (await screen.findByRole("heading", { name: "Summary" })).closest("section")!;
    expect(await within(summary).findByText("Cost of open positions")).toBeInTheDocument();
    expect(within(summary).getByText("₹96,020.00")).toBeInTheDocument();
    expect(within(summary).getByText(/\u2212₹1,250\.75/)).toHaveTextContent("(loss)");
    expect(within(summary).getByText("Not tracked")).toBeInTheDocument();
    expect(within(summary).getByText("Market value is not shown for this account.")).toBeInTheDocument();
    expect(within(summary).getByText(/1 position has no market value, because no licensed price is available for it\./)).toBeInTheDocument();
    expect(within(summary).getByText("From your files, not checked with the broker")).toBeInTheDocument();

    // Nothing that would read as a valuation, and no simulated mark on real history.
    expect(within(summary).queryByText("Equity")).not.toBeInTheDocument();
    expect(within(summary).queryByText("Unrealised profit or loss")).not.toBeInTheDocument();
    expect(within(summary).queryByText("Net exposure")).not.toBeInTheDocument();
    expect(within(summary).queryByText(brand.simulatedLabel)).not.toBeInTheDocument();
  });

  it("gives the reason in place of a missing price, never a zero", async () => {
    showImported();
    const positions = await screen.findByRole("table", { name: "Positions" });
    expect(within(positions).getAllByText("No licensed price")).toHaveLength(3);
    expect(within(positions).getByText("More sold than bought")).toBeInTheDocument();
    expect(within(positions).getByText("₹96,020.00")).toBeInTheDocument();
    const ledger = await screen.findByRole("table", { name: "Ledger entries" });
    expect(within(ledger).getAllByText("Imported trade")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Import trades" })).toHaveAttribute("href", "/import");
  });

  it("says so when the ledger cannot be reached, and shows no figure", async () => {
    const api = createFakeApi();
    api.failNext("GET", `/v1/accounts/${IDS.paper}/portfolio`, { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<PortfolioScreen />, api);
    expect(await screen.findByText("Could not load the summary")).toBeInTheDocument();
    expect(screen.queryByText("Equity")).not.toBeInTheDocument();
  });

  it("names ledger accounts in words and leaves an unknown one as it is", () => {
    expect(ledgerAccountName("broker:INR")).toBe("Held at broker INR");
    expect(ledgerAccountName("position:ins_01mahhkdjceds9btrx8bb9dwf2")).toBe("Position");
    expect(ledgerAccountName("realized_pnl:INR")).toBe("Realised profit or loss INR");
    expect(ledgerAccountName("income:dividend:INR")).toBe("Dividends INR");
    expect(ledgerAccountName("suspense:corporate_action:INR")).toBe("Cost waiting for the company's cash INR");
    expect(ledgerAccountName("opening_equity:INR")).toBe("Opening balance INR");
    expect(ledgerAccountName("other:INR")).toBe("other:INR");
  });

  it("puts the reasons for missing figures into words", () => {
    expect(
      absenceSentences([
        { field: "equity", reason: "NOT_LICENSED" },
        { field: "market_value:ins_a", reason: "NOT_LICENSED" },
        { field: "market_value:ins_b", reason: "NOT_LICENSED" },
        { field: "market_value:ins_c", reason: "NOT_YET_AVAILABLE" },
        { field: "fx:USD", reason: "NOT_YET_AVAILABLE" },
      ]),
    ).toEqual([
      "2 positions have no market value, because no licensed price is available for them.",
      "1 position has no price yet.",
      "Amounts in USD have no conversion rate yet, so they are not in the totals.",
    ]);
  });
});
