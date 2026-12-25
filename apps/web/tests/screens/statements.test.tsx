import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { OrderDialog } from "@/features/orders";
import { PortfolioScreen } from "@/features/portfolio";
import { StatementsScreen } from "@/features/statements";
import { fromLocalInput, toLocalInput } from "@/lib/format";
import { IDS, createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const T0 = "2026-12-24T09:15:00Z";
const inr = (amount: string) => ({ amount, currency: "INR" });

function onlyImported(): FakeApi {
  const api = createFakeApi();
  api.state.accounts = api.state.accounts.filter((account) => account.account_id === IDS.imported);
  return api;
}

describe("settlement dates (V3-12.01)", () => {
  const row = (over: Partial<Schemas["Settlement"]>): Schemas["Settlement"] => ({
    trade_id: "trd_1", account_id: IDS.paper, instrument_id: IDS.instrument, side: "BUY", quantity: "10", cash: inr("-29500"), trade_date: "2026-12-24", settlement_date: "2026-12-28",
    settles_at: "2026-12-27T18:30:00Z", cycle: "T+1", basis: "SOURCED", holidays_considered: false, status: "PENDING", simulated: true, ...over,
  });

  it("says which dates are assumed, that none is confirmed and that holidays are not known", async () => {
    const api = createFakeApi();
    api.state.settlements = [row({}), row({ trade_id: "trd_2", basis: "ASSUMED", cycle: "T+0", status: "SETTLED" })];
    renderScreen(<PortfolioScreen />, api);
    const table = within(await screen.findByRole("table", { name: "Settlement dates" }));
    expect(table.getByText("Market rule")).toBeInTheDocument();
    expect(table.getByText("Assumed")).toBeInTheDocument();
    expect(table.getAllByText("Simulated")).toHaveLength(2);
    expect(screen.getByText(/No broker has confirmed these dates/)).toHaveTextContent("Exchange holidays are not known here");
  });

  it("splits cash and holdings into what has settled and what has not", async () => {
    const api = createFakeApi();
    api.state.portfolios[IDS.paper]!.cash_settlement = [{ currency: "INR", settled: inr("841840.25"), unsettled: inr("-29500") }];
    Object.assign(api.state.positions[IDS.paper]![0]!, { settled_quantity: "58", unsettled_quantity: "10" });
    renderScreen(<PortfolioScreen />, api);
    expect(await screen.findByText("₹29,500.00")).toBeInTheDocument();
    expect(screen.getByText(/still to be paid/)).toBeInTheDocument();
    expect(await screen.findAllByText("10 still to arrive")).not.toHaveLength(0);
  });
});

describe("conversion rates (V3-12.04)", () => {
  it("names the currency without a rate, takes one by hand and never calls it confirmed", async () => {
    const user = userEvent.setup();
    const api = onlyImported();
    api.state.portfolios[IDS.imported]!.absences = [{ field: "fx:USD", reason: "NOT_PROVIDED" }];
    renderScreen(<PortfolioScreen />, api);
    expect(await screen.findByText(/No rate for USD yet/)).toBeInTheDocument();
    // Cost, realised, fees and the number of positions all leave it out, and each says so.
    expect(screen.getAllByText("Without anything in USD")).toHaveLength(4);
    await user.click(screen.getByRole("button", { name: "Enter a rate" }));
    const save = screen.getByRole("button", { name: "Save rate" });
    await user.type(screen.getByLabelText("INR for 1 USD"), "0");
    expect(save).toBeDisabled();
    await user.clear(screen.getByLabelText("INR for 1 USD"));
    await user.type(screen.getByLabelText("INR for 1 USD"), "83.125");
    await user.click(save);
    await waitFor(() => expect(api.state.fxRates).toHaveLength(1));
    expect(api.state.fxRates[0]).toMatchObject({ from_currency: "USD", rate: "83.125", origin: "USER_PROVIDED" });
    await user.click(screen.getByRole("button", { name: "Show every rate entered" }));
    expect(within(await screen.findByRole("list", { name: "Every rate entered" })).getByText("Entered by hand, not confirmed")).toBeInTheDocument();
  });

  it("marks a rate in use as out of date, and stays away from an account with one currency", async () => {
    const api = createFakeApi();
    api.state.portfolios[IDS.paper]!.fx_rates = [{ from_currency: "USD", to_currency: "INR", rate: "80", as_of: "2026-12-01T00:00:00Z", origin: "SIMULATED", stale: true }];
    const { unmount } = renderScreen(<PortfolioScreen />, api);
    const used = within(await screen.findByRole("list", { name: "Rates in use" }));
    expect(used.getByText("Out of date")).toBeInTheDocument();
    expect(used.getByText("Made up for simulation")).toBeInTheDocument();
    unmount();
    renderScreen(<PortfolioScreen />);
    await screen.findByRole("heading", { name: "Compared with a statement" });
    expect(screen.queryByText("Currency conversion")).not.toBeInTheDocument();
  });
});

describe("comparing a statement (V3-12.02)", () => {
  it("sends what the person entered for a simulated account, without trades of a period, and shows the result", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<StatementsScreen />);
    await user.click(await screen.findByRole("button", { name: "Compare a statement" }));
    const send = screen.getByRole("button", { name: "Compare" });
    expect(send).toBeDisabled();
    await user.click(screen.getByLabelText("It lists what is held"));
    await user.click((await within(await screen.findByRole("list", { name: "Matching instruments" })).findAllByRole("button"))[0]!);
    await user.type(screen.getByLabelText("Quantity held"), "68");
    await user.click(screen.getByRole("button", { name: "Add holding" }));
    await user.click(await screen.findByLabelText("It shows the cash balance"));
    expect(send).toBeDisabled();
    await user.type(screen.getByLabelText("Cash (INR)"), "8,12,340.25");
    await user.click(send);
    expect(await screen.findByText("They agree")).toBeInTheDocument();
    expect(screen.getByText(/Compared holdings and cash on/)).toHaveTextContent("This does not make the books confirmed by the broker.");
    const sent = api.requests.find((item) => item.method === "POST" && item.path.endsWith("/statement-reconciliations"))!.body as Schemas["VenueStatement"];
    expect(sent).toMatchObject({ venue: "PAPER", origin: "SIMULATED", trades: [], positions: [{ quantity: "68" }], cash: [inr("812340.25")] });
    expect(sent.period_start).toBe(sent.period_end);
  });

  it("asks for every trade of a period on an imported account", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<StatementsScreen />, onlyImported());
    await user.click(await screen.findByRole("button", { name: "Compare a statement" }));
    expect(screen.getByText(/Cash is not compared/)).toBeInTheDocument();
    await user.click(screen.getByLabelText("It lists trades"));
    await user.type(screen.getByLabelText("Trades from"), "2026-01-01T00:00:00");
    await user.click((await within(await screen.findByRole("list", { name: "Matching instruments" })).findAllByRole("button"))[0]!);
    await user.type(screen.getByLabelText("Trade ID"), "T-77");
    await user.type(screen.getByLabelText("Quantity"), "5");
    await user.type(await screen.findByLabelText("Price (INR)"), "2,950.35");
    await user.type(screen.getByLabelText("Traded at"), "2026-01-02T10:15:30");
    await user.click(screen.getByRole("button", { name: "Add trade" }));
    await user.click(screen.getByRole("button", { name: "Compare" }));
    await waitFor(() => expect(api.state.statements).toHaveLength(1));
    const sent = api.requests.find((item) => item.method === "POST" && item.path.endsWith("/statement-reconciliations"))!.body as Schemas["VenueStatement"];
    expect(sent.origin).toBe("USER_PROVIDED");
    expect(sent.trades).toEqual([
      expect.objectContaining({ venue_execution_id: "T-77", side: "BUY", quantity: "5", price: inr("2950.35"), executed_at: new Date("2026-01-02T10:15:30").toISOString() }),
    ]);
    expect(sent).not.toHaveProperty("cash");
  });

  it("lists every difference and the activity found outside the platform, with what settles it", async () => {
    const api = createFakeApi();
    api.state.portfolios[IDS.paper]!.reconciliation_status = "EXCEPTION";
    api.state.outsideActivity = [
      { external_activity_id: "ext_1", account_id: IDS.paper, kind: "WITHDRAWAL", venue: "PAPER", status: "OPEN", statement_reconciliation_id: "rec_1", case_id: "cas_1", amount: inr("500"), as_of: T0, detected_at: T0, detail: "Money was taken out outside the platform.", simulated: true },
    ];
    api.state.statements = [
      {
        statement_reconciliation_id: "rec_1", account_id: IDS.paper, venue: "PAPER", origin: "SIMULATED", period_start: T0, period_end: T0, statement_sha256: "a".repeat(64), status: "EXCEPTION", compared: ["TRADES", "CASH"],
        statement_trades: 0, ledger_trades: 0, matched_trades: 0, breaks: [{ kind: "CASH_DIFFERS", field: "INR", ledger: "812340.25", statement: "811840.25", detail: "The books have more." }], reconciled_at: T0, simulated: true,
      },
    ];
    renderScreen(<StatementsScreen />, api);
    expect(await screen.findByText(/new orders that add exposure are refused in this account/)).toHaveTextContent("It is settled when a newer statement agrees");
    expect(within(await screen.findByRole("list", { name: "Activity outside this platform" })).getByText("Money taken out elsewhere")).toBeInTheDocument();
    expect(await screen.findByText("1 difference")).toBeInTheDocument();
    expect(screen.getByText("Cash differs")).toBeInTheDocument();
    expect(screen.getByText("Made-up statement")).toBeInTheDocument();
  });

  it("says which later statement withdrew a trade that an earlier one listed", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    const later = "2026-12-25T10:00:00Z";
    api.state.outsideActivity = [
      { external_activity_id: "ext_1", account_id: IDS.paper, kind: "TRADE", venue: "PAPER", status: "RESOLVED", statement_reconciliation_id: "rec_1", case_id: "cas_1", as_of: T0, detected_at: T0, resolved_at: later, resolution: "NOT_IN_LATER_STATEMENT", resolved_by_statement_reconciliation_id: "rec_2", detail: "The statement lists an execution the platform did not make.", simulated: true },
    ];
    api.state.statements = [
      { statement_reconciliation_id: "rec_2", account_id: IDS.paper, venue: "PAPER", origin: "SIMULATED", period_start: T0, period_end: later, statement_sha256: "a".repeat(64), status: "RECONCILED", compared: ["TRADES"], statement_trades: 0, ledger_trades: 0, matched_trades: 0, breaks: [], reconciled_at: later, simulated: true },
    ];
    renderScreen(<StatementsScreen />, api);
    await user.click(await screen.findByRole("button", { name: "Show settled ones too" }));
    const list = within(await screen.findByRole("list", { name: "Activity outside this platform" }));
    expect(list.getByText("Settled")).toBeInTheDocument();
    await waitFor(() => expect(list.getByText(/the earlier statement is taken to have been wrong/)).toHaveTextContent(/It was the statement as of 25 Dec 2026/));
  });

  it("reads a local time and gives the same moment back", () => {
    expect(fromLocalInput(toLocalInput(new Date(T0)))).toBe(new Date(T0).toISOString());
    expect(fromLocalInput("")).toBeNull();
  });
});

describe("an order refused because the books differ (V3-12.02)", () => {
  function refused(checks: Schemas["RiskCheck"][]): FakeApi {
    const api = createFakeApi();
    Object.assign(api.state.orders[0]!, { state: "RISK_REJECTED", reason_codes: ["INCOMPLETE_EVIDENCE"], risk_decision_id: "rsk_books" });
    Object.assign(api.state.riskDecisions[0]!, { risk_decision_id: "rsk_books", reason_codes: ["INCOMPLETE_EVIDENCE"], checks });
    return api;
  }

  it("says why, what still passes and what lifts it", async () => {
    const api = refused([{ check: "books_reconciled", passed: false, limit: "0", observed: "1" }]);
    renderScreen(<OrderDialog orderId={api.state.orders[0]!.order_id} onOpen={() => {}} onClose={() => {}} />, api);
    const why = within(await screen.findByRole("region", { name: "Why it was refused" }));
    expect(await why.findByText("The books do not match a statement or a fill")).toBeInTheDocument();
    expect(why.getByText(/lifts by itself when a newer statement agrees with the books/)).toHaveTextContent("Orders that only reduce a position still pass");
    expect(why.getByRole("link", { name: "See the differences" })).toHaveAttribute("href", "/portfolio/statements");
    expect(why.queryByText(/Limit 0/)).not.toBeInTheDocument();
  });

  it.each([
    ["connector_in_force", "SIM SUSPENDED", "The connection to this market is suspended or has ended"],
    ["legal_rule_in_force", "EQUITY:GENERATED EXPIRED", "The rule that allows this kind of market is suspended or has ended"],
  ])("says what still works when %s fails", async (check, observed, title) => {
    const api = refused([{ check, passed: false, limit: null, observed }]);
    renderScreen(<OrderDialog orderId={api.state.orders[0]!.order_id} onOpen={() => {}} onClose={() => {}} />, api);
    const why = within(await screen.findByRole("region", { name: "Why it was refused" }));
    expect(await why.findByText(title)).toBeInTheDocument();
    expect(why.getByText(/You can still cancel orders and reduce a position/)).toBeInTheDocument();
  });

  it("falls back to the reason when the decision is no longer among the newest", async () => {
    const api = refused([]);
    api.state.riskDecisions = [];
    renderScreen(<OrderDialog orderId={api.state.orders[0]!.order_id} onOpen={() => {}} onClose={() => {}} />, api);
    expect(await screen.findByText("Something needed for the decision was missing")).toBeInTheDocument();
  });
});
