import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { OrderDialog } from "@/features/orders";
import { createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

function open(state: Schemas["OrderState"], change: Partial<Schemas["OrderReconciliation"]> | null): FakeApi {
  const api = createFakeApi();
  const order = api.state.orders.find((item) => item.state === state)!;
  if (change) {
    api.state.reconciliations = [
      {
        reconciliation_id: "rec_01jg2m4t6y8a0c2e4g6j8m0p2r",
        account_id: order.account_id,
        order_id: order.order_id,
        decision_id: "dec_01jg2m4t6y8a0c2e4g6j8m0p2r",
        instrument_id: order.intent.instrument_id,
        status: "RECONCILED",
        order_state: state,
        checks: (["FILL", "POSITION", "CASH"] as const).map((name) => ({ name, agrees: true, expected: "5", found: "5", detail: null })),
        reconciled_at: "2026-12-24T09:15:00Z",
        simulated: true,
        ...change,
      },
    ];
  }
  renderScreen(<OrderDialog orderId={order.order_id} onOpen={() => undefined} onClose={() => undefined} />, api);
  return api;
}

describe("order against the books (V3-27.05)", () => {
  it("says that the fills, the position and the cash agree", async () => {
    open("FILLED", {});
    expect(await screen.findByText("They agree")).toBeInTheDocument();
    expect(screen.getAllByText("Agrees")).toHaveLength(3);
  });

  it("shows what differs, and that nothing was changed", async () => {
    open("FILLED", {
      status: "EXCEPTION",
      checks: [
        { name: "FILL", agrees: false, expected: "5", found: null, detail: "A counted fill has not arrived." },
        { name: "POSITION", agrees: true, expected: "0", found: "0", detail: null },
        { name: "CASH", agrees: true, expected: "0", found: "0", detail: null },
      ],
    });
    expect(await screen.findByText("A difference was found")).toBeInTheDocument();
    expect(screen.getByText(/A counted fill has not arrived/)).toHaveTextContent("Expected 5, found not known.");
    expect(screen.getByText(/Nothing was changed to make them agree/)).toBeInTheDocument();
  });

  it("does not claim agreement before there is a comparison", async () => {
    open("FILLED", null);
    expect(await screen.findByText("The ledger has not compared this order yet.")).toBeInTheDocument();
    expect(screen.queryByText("They agree")).not.toBeInTheDocument();
  });

  it("asks nothing about an order that is still open", async () => {
    const api = open("WORKING", null);
    await screen.findByText("Still open");
    await waitFor(() => expect(api.requests.some((item) => item.path.startsWith("/v1/journal"))).toBe(true));
    expect(api.requests.some((item) => item.path.endsWith("/reconciliations"))).toBe(false);
  });
});
