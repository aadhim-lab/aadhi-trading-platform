import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { JournalCard, OrderNotes, readTags } from "@/features/journal";
import { IDS, createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const note = (over: Partial<Schemas["JournalNote"]>): Schemas["JournalNote"] => ({
  note_id: "nte_1",
  account_id: IDS.paper,
  text: "Bought too late.",
  tags: ["late-entry"],
  author_id: IDS.user,
  created_at: "2026-12-24T09:15:00Z",
  updated_at: "2026-12-24T09:15:00Z",
  version: 1,
  simulated: true,
  ...over,
});

function withNotes(...notes: Schemas["JournalNote"][]): FakeApi {
  const api = createFakeApi();
  api.state.notes = notes;
  return api;
}

describe("journal notes (V3-29.06)", () => {
  it("writes a note with tags", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<JournalCard accountId={IDS.paper} />);
    await user.click(await screen.findByRole("button", { name: "Write a note" }));
    await user.type(screen.getByLabelText("Note"), "Followed the plan.");
    await user.type(screen.getByLabelText("Tags (optional)"), "Breakout, Late entry");
    await user.click(screen.getByRole("button", { name: "Save note" }));
    expect(await screen.findByText("Followed the plan.")).toBeInTheDocument();
    expect(api.state.notes[0]).toMatchObject({ account_id: IDS.paper, tags: ["breakout", "late-entry"] });
  });

  it("changes a note against the version that was read, and shows a conflict without losing the text", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<JournalCard accountId={IDS.paper} />, withNotes(note({})));
    await user.click(await screen.findByRole("button", { name: "Change" }));
    api.state.notes[0] = note({ version: 2, text: "Changed elsewhere." });
    await user.type(screen.getByLabelText("Note"), " Waited too long.");
    await user.click(screen.getByRole("button", { name: "Save note" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByLabelText("Note")).toHaveValue("Bought too late. Waited too long.");
    expect(api.state.notes[0]!.text).toBe("Changed elsewhere.");
  });

  it("asks before removing", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<JournalCard accountId={IDS.paper} />, withNotes(note({})));
    await user.click(await screen.findByRole("button", { name: "Remove" }));
    expect(api.state.notes).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Remove note" }));
    await waitFor(() => expect(api.state.notes).toHaveLength(0));
  });

  it("shows markup in a note as text and offers no change to someone else's", async () => {
    renderScreen(<JournalCard accountId={IDS.paper} />, withNotes(note({ text: "<img src=x onerror=alert(1)>", author_id: "usr_other" })));
    expect(await screen.findByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
    expect(await screen.findByText("by someone else")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change" })).not.toBeInTheDocument();
  });

  it("filters by a tag", async () => {
    const user = userEvent.setup();
    renderScreen(<JournalCard accountId={IDS.paper} />, withNotes(note({}), note({ note_id: "nte_2", text: "Good exit.", tags: ["exit"] })));
    await user.click(await screen.findByRole("button", { name: "Show notes tagged exit" }));
    await waitFor(() => expect(screen.queryByText("Bought too late.")).not.toBeInTheDocument());
    expect(screen.getByText("Good exit.")).toBeInTheDocument();
  });

  it("keeps an order's notes with the order", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<OrderNotes accountId={IDS.paper} subject={{ order_id: "ord_9", instrument_id: IDS.instrument }} />, withNotes(note({})));
    const box = within(await screen.findByRole("region", { name: "Your notes" }));
    expect(await box.findByText("No notes on this order.")).toBeInTheDocument();
    await user.click(box.getByRole("button", { name: "Write a note" }));
    await user.type(box.getByLabelText("Note"), "Bought on the dip.");
    await user.click(box.getByRole("button", { name: "Save note" }));
    expect(await box.findByText("Bought on the dip.")).toBeInTheDocument();
    expect(api.state.notes[0]).toMatchObject({ order_id: "ord_9", instrument_id: IDS.instrument });
  });

  it("reads tags from words", () => {
    expect(readTags(" Late  entry, exit,, EXIT ")).toEqual(["late-entry", "exit"]);
  });
});
