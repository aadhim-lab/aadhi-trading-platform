import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { PeopleScreen } from "@/features/people";
import { CREDENTIALS } from "../support/fake-api";
import { renderScreen } from "../support/render";

describe("people screen (V3-03.07, V3-03.11)", () => {
  it("invites someone after a fresh authenticator code and shows the one-time link", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<PeopleScreen />);
    await user.click(screen.getByRole("button", { name: "Invite someone" }));
    await user.type(screen.getByLabelText("Email"), "bob@example.com");
    await user.click(screen.getByLabelText("Risk officer"));
    await user.click(screen.getByRole("button", { name: "Create invitation" }));

    expect(await screen.findByText(/Confirm it is you/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Six-digit code"), CREDENTIALS.code);
    await user.click(screen.getByRole("button", { name: "Confirm and continue" }));

    const link = await screen.findByLabelText("Invitation link");
    expect(link).toHaveValue(`${window.location.origin}/accept-invitation?token=one-time-token`);
    const sent = api.requests.filter((item) => item.method === "POST" && item.path === "/v1/invitations");
    expect(sent).toHaveLength(2);
    expect(sent[0]!.headers.get("idempotency-key")).toBe(sent[1]!.headers.get("idempotency-key"));
    expect(sent[1]!.body).toEqual({ email: "bob@example.com", roles: ["RISK_OFFICER"] });
    expect(api.state.invitations).toHaveLength(1);
  });

  it("withdraws a waiting invitation", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<PeopleScreen />);
    api.state.steppedUp = true;
    await user.click(screen.getByRole("button", { name: "Invite someone" }));
    await user.type(screen.getByLabelText("Email"), "bob@example.com");
    await user.click(screen.getByLabelText("Researcher"));
    await user.click(screen.getByRole("button", { name: "Create invitation" }));
    await user.click(await screen.findByRole("button", { name: "Done" }));
    await user.click((await screen.findAllByRole("button", { name: "Withdraw the invitation for bob@example.com" }))[0]!);
    await waitFor(() => expect(api.state.invitations[0]!.status).toBe("REVOKED"));
    expect((await screen.findAllByText("Withdrawn")).length).toBeGreaterThan(0);
  });

  it("shows the server's refusal when two roles may not be held together", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<PeopleScreen />);
    api.state.steppedUp = true;
    await user.click((await screen.findAllByRole("button", { name: "Change roles of Bala Iyer" }))[0]!);
    const dialog = screen.getByRole("dialog", { name: "Roles of Bala Iyer" });
    await user.click(within(dialog).getByLabelText("Risk officer"));
    await user.click(within(dialog).getByLabelText("Trading operator"));
    await user.click(within(dialog).getByRole("button", { name: "Save roles" }));
    expect(await within(dialog).findByText(/cannot be held by the same person/)).toBeInTheDocument();
    expect(within(dialog).getByText(/Separation of duties/)).toBeInTheDocument();
    expect(api.state.members[1]!.roles).toEqual(["RESEARCHER"]);
  });

  it("removes a person only after confirmation, and never offers to remove yourself", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<PeopleScreen />);
    api.state.steppedUp = true;
    await screen.findAllByText("Bala Iyer");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Remove Asha Rao" })).not.toBeInTheDocument());
    await user.click(screen.getAllByRole("button", { name: "Remove Bala Iyer" })[0]!);
    expect(api.state.members).toHaveLength(2);
    const dialog = screen.getByRole("dialog", { name: "Remove from workspace" });
    await user.click(within(dialog).getByRole("button", { name: "Remove Bala Iyer" }));
    await waitFor(() => expect(api.state.members).toHaveLength(1));
  });
});
