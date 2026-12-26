import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AcceptInvitationForm } from "@/features/accept-invitation";
import { SignInScreen } from "@/features/sign-in";
import { handleSession } from "@/lib/server/auth";
import { CREDENTIALS, createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

/**
 * The page talks to this site's /session routes. Here those routes are the real handlers,
 * wired to the stand-in API, with a cookie jar standing in for the browser's.
 */
function wire(api: FakeApi): { pageSaw: string[]; jar: Map<string, string> } {
  const jar = new Map<string, string>();
  const pageSaw: string[] = [];
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const step = { "/session/organization/start": "organization-start", "/session/organization/finish": "organization-finish", "/session/sign-in": "sign-in", "/session/mfa/enrol": "enrol", "/session/mfa/enrol/confirm": "enrol-confirm", "/session/mfa/verify": "verify" }[path];
    if (!step) throw new Error(`unexpected call to ${path}`);
    const headers = new Headers(init?.headers);
    headers.set("host", "web.test");
    headers.set("origin", "http://web.test");
    headers.set("cookie", [...jar].map(([name, value]) => `${name}=${value}`).join("; "));
    const response = await handleSession(
      step as Parameters<typeof handleSession>[0],
      new Request(`http://web.test${path}`, { method: "POST", headers, body: init?.body ?? null }),
      { url: "http://api.test/api", fetch: api.fetch },
    );
    for (const cookie of response.headers.getSetCookie()) {
      const [pair] = cookie.split(";");
      const [name, value] = pair!.split("=");
      if (cookie.includes("Max-Age=0")) jar.delete(name!);
      else jar.set(name!, value!);
    }
    pageSaw.push(await response.clone().text());
    return response;
  });
  return { pageSaw, jar };
}

describe("sign-in screen (V3-04.01)", () => {
  let api: FakeApi;
  beforeEach(() => {
    api = createFakeApi();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("signs in with password and authenticator code, then goes to the requested page", async () => {
    const user = userEvent.setup();
    const { pageSaw } = wire(api);
    const go = vi.fn();
    render(<SignInScreen next="/risk" go={go} />);
    await user.type(screen.getByLabelText("Email"), CREDENTIALS.email);
    await user.type(screen.getByLabelText("Password"), CREDENTIALS.password);
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await user.type(await screen.findByLabelText("Six-digit code"), CREDENTIALS.code);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(go).toHaveBeenCalledWith("/risk"));
    expect(pageSaw.join("")).not.toMatch(/access-|refresh-|mfa-/);
  });

  it("gives one generic message for a wrong password and never says which part was wrong", async () => {
    const user = userEvent.setup();
    wire(api);
    render(<SignInScreen go={vi.fn()} />);
    await user.type(screen.getByLabelText("Email"), CREDENTIALS.email);
    await user.type(screen.getByLabelText("Password"), "wrong");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Those details were not accepted. Check them and try again.");
    expect(screen.getByLabelText("Password")).toBeInTheDocument();
  });

  it("keeps the person on the code step after a mistyped code, and lets them start again", async () => {
    const user = userEvent.setup();
    const { jar } = wire(api);
    const go = vi.fn();
    render(<SignInScreen go={go} />);
    const password = async () => {
      await user.clear(screen.getByLabelText("Email"));
      await user.type(screen.getByLabelText("Email"), CREDENTIALS.email);
      await user.type(screen.getByLabelText("Password"), CREDENTIALS.password);
      await user.click(screen.getByRole("button", { name: "Sign in" }));
    };
    await password();
    await user.type(await screen.findByLabelText("Six-digit code"), "000000");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Those details were not accepted.");
    expect(screen.getByLabelText("Six-digit code")).toHaveValue("");
    await user.click(screen.getByRole("button", { name: "Start again" }));
    await password();
    // The cookie that links the steps runs out while the person looks for their phone.
    await screen.findByLabelText("Six-digit code");
    jar.clear();
    await user.type(screen.getByLabelText("Six-digit code"), CREDENTIALS.code);
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That took too long.");
    expect(screen.getByLabelText("Password")).toBeInTheDocument();
    expect(go).not.toHaveBeenCalled();
  });

  it("accepts a recovery code in place of the authenticator app", async () => {
    const user = userEvent.setup();
    wire(api);
    const go = vi.fn();
    render(<SignInScreen go={go} />);
    await user.type(screen.getByLabelText("Email"), CREDENTIALS.email);
    await user.type(screen.getByLabelText("Password"), CREDENTIALS.password);
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await user.click(await screen.findByRole("button", { name: "Use a recovery code instead" }));
    await user.type(screen.getByLabelText("Recovery code"), "AAAA-1111");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(go).toHaveBeenCalledWith("/"));
  });

  it("sets up an authenticator app on first sign-in and shows the recovery codes once", async () => {
    const user = userEvent.setup();
    api.state.mfaEnrolled = false;
    wire(api);
    const go = vi.fn();
    render(<SignInScreen go={go} />);
    await user.type(screen.getByLabelText("Email"), CREDENTIALS.email);
    await user.type(screen.getByLabelText("Password"), CREDENTIALS.password);
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("img", { name: "QR code for your authenticator app" })).toBeInTheDocument();
    expect(screen.getByText("JBSWY3DPEHPK3PXP")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Six-digit code"), CREDENTIALS.code);
    await user.click(screen.getByRole("button", { name: "Turn on two-step sign-in" }));
    expect(await screen.findByText("AAAA-1111")).toBeInTheDocument();
    const proceed = screen.getByRole("button", { name: /Continue to/ });
    expect(proceed).toBeDisabled();
    await user.click(screen.getByLabelText("I have saved these codes"));
    await user.click(proceed);
    expect(go).toHaveBeenCalledWith("/");
  });
});

describe("sign-in at the person's organization (V3-05.02)", () => {
  let api: FakeApi;
  beforeEach(() => {
    api = createFakeApi();
    window.sessionStorage.clear();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    window.history.replaceState(null, "", "/");
  });

  async function leave(go: (path: string) => void) {
    const user = userEvent.setup();
    const page = render(<SignInScreen next="/risk" go={go} />);
    await user.click(screen.getByRole("button", { name: "Use your organization's account" }));
    await user.type(screen.getByLabelText("Organization code"), CREDENTIALS.organization);
    await user.click(screen.getByRole("button", { name: "Continue to your organization" }));
    await waitFor(() => expect(go).toHaveBeenCalled());
    page.unmount();
    return user;
  }

  it("goes to the provider, comes back, asks for our code and opens the requested page", async () => {
    const { pageSaw, jar } = wire(api);
    const go = vi.fn();
    const user = await leave(go);
    expect(go).toHaveBeenLastCalledWith(expect.stringMatching(/^https:\/\/login\.example\.com\/authorize/));

    window.history.replaceState(null, "", `/sign-in/organization/one?code=${CREDENTIALS.organizationAnswer}&state=s`);
    render(<SignInScreen returned={{ provider_id: "one", code: CREDENTIALS.organizationAnswer, state: "s" }} go={go} />);
    await user.type(await screen.findByLabelText("Six-digit code"), CREDENTIALS.code);
    expect(window.location.search).toBe(""); // the code does not stay in the address
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(go).toHaveBeenLastCalledWith("/risk"));
    expect(pageSaw.join("")).not.toMatch(/access-|refresh-|mfa-|org-/);
    expect(jar.has("aq_org")).toBe(false);
  });

  it.each([
    ["the provider's answer is not accepted", { provider_id: "one", code: "wrong", state: "s" }],
    ["the person stopped at their organization", { provider_id: "one", code: "", state: "s" }],
  ])("says so when %s, and lets them try again", async (_, returned) => {
    wire(api);
    const go = vi.fn();
    await leave(go);
    render(<SignInScreen returned={returned} go={go} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your organization's sign-in was not finished.");
    expect(screen.getByLabelText("Organization code")).toBeInTheDocument();
  });

  it("does not take the answer of another organization's provider", async () => {
    wire(api);
    const go = vi.fn();
    await leave(go);
    render(<SignInScreen returned={{ provider_id: "two", code: CREDENTIALS.organizationAnswer, state: "s" }} go={go} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Your organization's sign-in was not finished.");
  });

  it("refuses an answer in a browser that did not ask", async () => {
    wire(api);
    render(<SignInScreen returned={{ provider_id: "one", code: CREDENTIALS.organizationAnswer, state: "s" }} go={vi.fn()} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("That took too long. Start again.");
    expect(screen.getByLabelText("Password")).toBeInTheDocument();
  });

  it("opens with the code from the administrator's link, and says when a code is unknown", async () => {
    const user = userEvent.setup();
    wire(api);
    render(<SignInScreen organization="org1.unknown.one" go={vi.fn()} />);
    expect(screen.getByLabelText("Organization code")).toHaveValue("org1.unknown.one");
    await user.click(screen.getByRole("button", { name: "Continue to your organization" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Use email and password instead" }));
    expect(screen.getByLabelText("Password")).toBeInTheDocument();
  });
});

describe("accepting an invitation", () => {
  it("sets a name and password, checks the password twice, then points to sign-in", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<AcceptInvitationForm token="good-invitation" />);
    await user.type(screen.getByLabelText("Your name"), "Asha Rao");
    await user.type(screen.getByLabelText("Choose a password"), "short");
    expect(screen.getByText("Use at least 12 characters.")).toBeInTheDocument();
    await user.clear(screen.getByLabelText("Choose a password"));
    await user.type(screen.getByLabelText("Choose a password"), "four random long words");
    await user.type(screen.getByLabelText("Type the password again"), "four random long word");
    expect(screen.getByText("The two passwords do not match.")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Type the password again"), "s");
    await user.click(await screen.findByRole("checkbox", { name: "I have read this and agree" }));
    await user.click(screen.getByRole("button", { name: "Create my account" }));
    expect(await screen.findByText(/Your account is ready, Asha Rao/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/sign-in");
    const sent = api.requests.find((item) => item.path === "/v1/auth/invitations/accept")!;
    expect(sent.body).toEqual({ invitation_token: "good-invitation", display_name: "Asha Rao", password: "four random long words", notice_version: 1 });
  });

  it("says what is missing when the link has no code, and takes the whole link pasted with a line break", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<AcceptInvitationForm token={undefined} />);
    expect(screen.getByRole("status")).toHaveTextContent("This link is cut short: the long code at its end is missing.");
    const field = screen.getByLabelText("Invitation link or code");
    await user.type(field, "https://quant.example/accept-invitation");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(screen.getByText(/There is no code in this/)).toBeInTheDocument();
    await user.clear(field);
    await user.type(field, "https://quant.example/accept-invitation?token=good- invitation ");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.type(screen.getByLabelText("Your name"), "Asha Rao");
    await user.type(screen.getByLabelText("Choose a password"), "four random long words");
    await user.type(screen.getByLabelText("Type the password again"), "four random long words");
    await user.click(await screen.findByRole("checkbox", { name: "I have read this and agree" }));
    await user.click(screen.getByRole("button", { name: "Create my account" }));
    expect(await screen.findByText(/Your account is ready/)).toBeInTheDocument();
    expect(api.requests.find((item) => item.path === "/v1/auth/invitations/accept")!.body).toMatchObject({ invitation_token: "good-invitation" });
  });

  it("offers to paste the code again when the server refuses it", async () => {
    const user = userEvent.setup();
    renderScreen(<AcceptInvitationForm token="cut-off" />);
    await user.type(screen.getByLabelText("Your name"), "Asha Rao");
    await user.type(screen.getByLabelText("Choose a password"), "four random long words");
    await user.type(screen.getByLabelText("Type the password again"), "four random long words");
    await user.click(await screen.findByRole("checkbox", { name: "I have read this and agree" }));
    await user.click(screen.getByRole("button", { name: "Create my account" }));
    await user.click(await screen.findByRole("button", { name: "Paste the link or code again" }));
    expect(screen.getByLabelText("Invitation link or code")).toHaveValue("");
  });

  async function fillIn(user: ReturnType<typeof userEvent.setup>) {
    await user.type(screen.getByLabelText("Your name"), "Asha Rao");
    await user.type(screen.getByLabelText("Choose a password"), "four random long words");
    await user.type(screen.getByLabelText("Type the password again"), "four random long words");
  }

  it("shows every point of the notice and waits for the person to agree", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<AcceptInvitationForm token="good-invitation" />);
    await fillIn(user);
    const notice = await screen.findByRole("region", { name: "Before you join" });
    expect(notice).toHaveTextContent("Everything here is simulated.");
    expect(notice).toHaveTextContent("You can leave at any time.");
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Create my account" })).toBeDisabled();
    await user.type(screen.getByLabelText("Your name"), "{Enter}");
    expect(api.requests.some((item) => item.path === "/v1/auth/invitations/accept")).toBe(false);
  });

  it("shows the new notice, unticked, when it changed in the meantime", async () => {
    const user = userEvent.setup();
    const { api } = renderScreen(<AcceptInvitationForm token="good-invitation" />);
    await fillIn(user);
    await user.click(await screen.findByRole("checkbox"));
    api.state.notice = { version: 2, title: "Before you join", points: ["A new point."] };
    await user.click(screen.getByRole("button", { name: "Create my account" }));
    expect(await screen.findByText("A new point.")).toBeInTheDocument();
    expect(screen.queryByText("You can leave at any time.")).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("The notice has changed since you opened this page.");
    expect(screen.getByRole("checkbox")).not.toBeChecked();
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Create my account" }));
    expect(await screen.findByText(/Your account is ready/)).toBeInTheDocument();
  });

  it("does not let the person continue while the notice cannot be loaded", async () => {
    const user = userEvent.setup();
    const api = createFakeApi();
    const notice = api.state.notice;
    api.state.notice = null;
    renderScreen(<AcceptInvitationForm token="good-invitation" />, api);
    await fillIn(user);
    expect(await screen.findByText("Could not load the notice you need to agree to")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create my account" })).toBeDisabled();
    api.state.notice = notice;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("checkbox")).toBeInTheDocument();
  });

  it("sends a person who already has an account to sign-in, and keeps the box ticked", async () => {
    const user = userEvent.setup();
    renderScreen(<AcceptInvitationForm token="known-person" />);
    await fillIn(user);
    await user.click(await screen.findByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Create my account" }));
    const answer = await screen.findByRole("alert");
    expect(answer).toHaveTextContent("An account already exists for this email. Sign in instead.");
    expect(within(answer).getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/sign-in");
    expect(screen.getByRole("checkbox")).toBeChecked();
  });
});
