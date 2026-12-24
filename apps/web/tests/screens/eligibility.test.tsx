import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { EligibilityScreen } from "@/features/eligibility";
import { renderScreen } from "../support/render";

describe("what may be traded (V3-06.02)", () => {
  it("says what is permitted and refused, with the open points, and never as legal advice", async () => {
    renderScreen(<EligibilityScreen />);
    const card = (await screen.findByRole("heading", { name: "Share" })).closest("section")!;
    const [paper, real] = within(card).getAllByRole("listitem").filter((item) => item.querySelector("details"));
    expect(paper).toHaveTextContent("Paper, generated prices");
    expect(within(paper!).getByText("Permitted here")).toBeInTheDocument();
    expect(within(paper!).getByText("Not confirmed by a lawyer")).toBeInTheDocument();
    expect(real).toHaveTextContent("Assisted and Autonomous, real prices");
    expect(within(real!).getByText("Refused")).toBeInTheDocument();
    expect(within(real!).getByText("Broker approval.")).toBeInTheDocument();
    expect(screen.getByText(/It is not legal advice/)).toBeInTheDocument();
  });
});
