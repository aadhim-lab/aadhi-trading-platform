import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { ImportScreen, MAX_IMPORT_BYTES } from "@/features/import";
import { IDS, createFakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const csv = (name = "tradebook-EQ.csv", body = "symbol,isin,trade_date\nRELIANCE,INE002A01018,2026-11-03\n") =>
  new File([body], name, { type: "text/csv" });

describe("import screen (V3-13.15)", () => {
  it("previews a tradebook, then adds it only after confirmation", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<ImportScreen />);
    await user.upload(await screen.findByLabelText("Tradebook file"), csv());
    await user.click(screen.getByRole("button", { name: "Read the file" }));

    expect(await screen.findByRole("heading", { name: "Check before adding" })).toBeInTheDocument();
    expect(screen.getByText("Some rows not recognised")).toBeInTheDocument();
    expect(screen.getByText("Rows in the file").nextElementSibling).toHaveTextContent("12");
    expect(screen.getByText("New trades").nextElementSibling).toHaveTextContent("8");
    expect(screen.getByText("Already imported").nextElementSibling).toHaveTextContent("2");
    const left = screen.getByRole("table", { name: "Rows left out" });
    expect(within(left).getByText("NSE:NEWCO is not in the instrument list yet.")).toBeInTheDocument();

    const sent = api.requests.find((item) => item.method === "POST" && item.path === "/v1/imports")!;
    const form = sent.body as FormData;
    expect(form.get("account_id")).toBe(IDS.imported);
    expect(form.get("source")).toBe("ZERODHA_TRADEBOOK_CSV");
    expect((form.get("file") as File).name).toBe("tradebook-EQ.csv");
    expect(await (form.get("file") as File).text()).toContain("INE002A01018");
    // Nothing is added by the preview.
    expect(api.state.imports[0]!.status).toBe("NEEDS_MAPPING");

    await user.click(screen.getByRole("button", { name: "Add 9 trades" }));
    expect(await screen.findByText("9 trades were added to the account.")).toBeInTheDocument();
    expect(api.state.imports[0]!.status).toBe("APPLIED");
    expect(screen.getByRole("link", { name: "See the portfolio" })).toHaveAttribute("href", "/portfolio");
  });

  it("creates an imported account first when there is none", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.accounts = api.state.accounts.filter((account) => account.kind === "PAPER");
    renderScreen(<ImportScreen />, api);
    expect(await screen.findByLabelText("Name of the new account")).toHaveValue("Zerodha history");
    await user.upload(screen.getByLabelText("Tradebook file"), csv("tradebook.xlsx"));
    await user.click(screen.getByRole("button", { name: "Read the file" }));
    await screen.findByRole("heading", { name: "Check before adding" });

    const created = api.state.accounts.find((account) => account.kind === "IMPORTED")!;
    expect(created).toMatchObject({ name: "Zerodha history", broker: "zerodha", simulated: false });
    const sent = api.requests.find((item) => item.method === "POST" && item.path === "/v1/imports")!;
    expect((sent.body as FormData).get("account_id")).toBe(created.account_id);
    expect((sent.body as FormData).get("source")).toBe("ZERODHA_TRADEBOOK_XLSX");
  });

  it("refuses the wrong kind of file and a file that is too large before sending anything", async () => {
    const user = userEvent.setup({ applyAccept: false });
    const { api } = renderScreen(<ImportScreen />);
    const input = await screen.findByLabelText("Tradebook file");
    await user.upload(input, new File(["x"], "statement.pdf", { type: "application/pdf" }));
    expect(screen.getByText("Choose a .csv or .xlsx tradebook file.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Read the file" })).toBeDisabled();

    const large = csv();
    Object.defineProperty(large, "size", { value: MAX_IMPORT_BYTES + 1 });
    await user.upload(input, large);
    expect(screen.getByText("This file is larger than 10 MB.")).toBeInTheDocument();
    expect(api.requests.some((item) => item.path === "/v1/imports")).toBe(false);
  });

  it("says nothing was added when the service rejects the file", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.nextImport = {
      status: "REJECTED",
      counts: { rows_total: 0, rows_new: 0, rows_amended: 0, rows_duplicate: 0, rows_unmapped: 0, rows_invalid: 0 },
      issues: [{ row: 0, kind: "INVALID_VALUE", message: "The file is not a Zerodha tradebook." }],
    };
    renderScreen(<ImportScreen />, api);
    await user.upload(await screen.findByLabelText("Tradebook file"), csv());
    await user.click(screen.getByRole("button", { name: "Read the file" }));
    expect(await screen.findByText("The file is not a Zerodha tradebook. Nothing was added.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Add/ })).not.toBeInTheDocument();
  });

  it("keeps the same idempotency key when the same upload is sent again after a failure", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.failNext("POST", "/v1/imports", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    renderScreen(<ImportScreen />, api);
    await user.upload(await screen.findByLabelText("Tradebook file"), csv());
    await user.click(screen.getByRole("button", { name: "Read the file" }));
    await screen.findByRole("alert");
    await user.click(screen.getByRole("button", { name: "Read the file" }));
    await screen.findByRole("heading", { name: "Check before adding" });
    const sent = api.requests.filter((item) => item.method === "POST" && item.path === "/v1/imports");
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[0]!.headers.get("idempotency-key")).toBe(sent[1]!.headers.get("idempotency-key"));
  });
});
