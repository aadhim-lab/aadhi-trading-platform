import { createHash } from "node:crypto";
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
    const left = screen.getByRole("table", { name: "Rows to check" });
    expect(within(left).getByText("NSE:NEWCO is not in the instrument list yet.")).toBeInTheDocument();

    const sent = api.requests.find((item) => item.method === "POST" && item.path === "/v1/imports")!;
    const form = sent.body as FormData;
    expect(form.get("account_id")).toBe(IDS.imported);
    expect(form.get("source")).toBe("ZERODHA_TRADEBOOK_CSV");
    expect((form.get("file") as File).name).toBe("tradebook-EQ.csv");
    expect(await (form.get("file") as File).text()).toContain("INE002A01018");
    // The file was announced first, by its size and hash, and is sent with that token (V3-28.06).
    const announced = api.requests.find((item) => item.path === "/v1/imports/upload-sessions")!;
    expect(announced.body).toEqual({
      account_id: IDS.imported,
      source: "ZERODHA_TRADEBOOK_CSV",
      file_sha256: createHash("sha256").update(await (form.get("file") as File).text()).digest("hex"),
      file_bytes: (form.get("file") as File).size,
    });
    expect(form.get("upload_token")).toMatch(/^upload_/);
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

  async function chooseColumns(user: ReturnType<typeof userEvent.setup>) {
    await user.selectOptions(await screen.findByLabelText("Broker"), "Another broker");
    await user.upload(screen.getByLabelText("Trade file"), csv("history.csv"));
    await user.click(screen.getByRole("button", { name: "Read the file" }));
    await screen.findByRole("heading", { name: "Which column is which?" });
  }

  it("reads a file of another broker once the person says which column is which (V3-28.01)", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.nextImport = {
      ...api.state.nextImport,
      unmapped_symbols: ["NEWCO"],
      sample: [{ row: 4, symbol: "RELIANCE", exchange: "NSE", side: "BUY", quantity: "10", price: { amount: "2331.5", currency: "INR" }, executed_at: "2026-11-02T18:30:00Z" }],
      issues: [...(api.state.nextImport.issues ?? []), { row: 4, kind: "AMBIGUOUS_TIMESTAMP", message: "No time of day." }],
    };
    renderScreen(<ImportScreen />, api);
    await chooseColumns(user);
    // What the headings tell is filled in; what they do not tell is asked for.
    expect(screen.getByLabelText("Symbol or name")).toHaveDisplayValue("Scrip");
    expect(screen.getByText("Still needed: the broker, price of one, in rupees, the exchange, how the dates are written.")).toBeInTheDocument();
    const read = screen.getByRole("button", { name: "Read the trades" });
    expect(read).toBeDisabled();
    await user.type(screen.getByLabelText("Name of the broker"), "Example Securities");
    await user.selectOptions(screen.getByLabelText("Price of one, in rupees"), "Qty");
    expect(screen.getByRole("alert")).toHaveTextContent("One column is chosen for two things.");
    await user.selectOptions(screen.getByLabelText("Price of one, in rupees"), "Net rate");
    await user.type(screen.getByLabelText("Exchange of every trade"), "nse");
    expect(read).toBeDisabled();
    await user.selectOptions(screen.getByLabelText("How dates are written"), "DAY_FIRST");
    await user.click(read);

    expect(await screen.findByRole("table", { name: "First rows" })).toHaveTextContent("NSE:RELIANCE");
    expect(screen.getByText("1 row has no time of day and is dated at the start of the day.")).toBeInTheDocument();
    expect(within(screen.getByRole("table", { name: "Rows to check" })).getAllByRole("row")).toHaveLength(2);
    const uploads = () => api.requests.filter((item) => item.method === "POST" && item.path === "/v1/imports").map((item) => item.body as FormData);
    expect(uploads()[0]!.get("source")).toBe("GENERIC_CSV");
    const mapping = JSON.parse(uploads()[0]!.get("mapping") as string) as Record<string, unknown>;
    expect(mapping).toMatchObject({ broker: "Example Securities", header_row: 3, exchange: "NSE", date_order: "DAY_FIRST", time_zone: "Asia/Kolkata" });
    expect(mapping.columns).toContainEqual({ field: "PRICE", column: 5, name: "Net rate" });

    // A share the list does not know by this name is found by its ISIN.
    await user.type(screen.getByLabelText("ISIN of NEWCO"), "ine000");
    expect(screen.getByRole("button", { name: "Read the file again" })).toBeDisabled();
    await user.type(screen.getByLabelText("ISIN of NEWCO"), "a01018");
    await user.click(screen.getByRole("button", { name: "Read the file again" }));
    await waitFor(() => expect(uploads()).toHaveLength(2));
    expect(JSON.parse(uploads()[1]!.get("mapping") as string)).toEqual({ ...mapping, isins: { NEWCO: "INE000A01018" } });
  });

  it("goes back to the choice of columns with what was chosen", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    api.state.importColumns = { ...api.state.importColumns, date_order: "DAY_FIRST", date_order_unclear: false };
    api.state.nextImport = { ...api.state.nextImport, status: "REJECTED", issues: [{ row: 0, kind: "INVALID_VALUE", message: "The time zone is not known." }] };
    renderScreen(<ImportScreen />, api);
    await chooseColumns(user);
    await user.type(screen.getByLabelText("Name of the broker"), "Example Securities");
    await user.type(screen.getByLabelText("Exchange of every trade"), "BSE");
    await user.selectOptions(screen.getByLabelText("Price of one, in rupees"), "Net rate");
    await user.click(screen.getByRole("button", { name: "Read the trades" }));
    await user.click(await screen.findByRole("button", { name: "Change the columns" }));
    expect(screen.getByLabelText("Name of the broker")).toHaveValue("Example Securities");
    expect(screen.getByLabelText("Exchange of every trade")).toHaveValue("BSE");
    expect(screen.getByLabelText("Price of one, in rupees")).toHaveDisplayValue("Net rate");
    expect(screen.getByLabelText("How dates are written")).toHaveValue("DAY_FIRST");
  });
});
