// @vitest-environment node
import { describe, expect, it } from "vitest";
import { deviceName, handleSession } from "@/lib/server/auth";
import { ACCESS_COOKIE, MFA_COOKIE, REFRESH_COOKIE } from "@/lib/server/session";
import { CREDENTIALS, createFakeApi, type FakeApi } from "../support/fake-api";

type Step = Parameters<typeof handleSession>[0];

function post(api: FakeApi, step: Step, body: unknown, cookies: Record<string, string> = {}, origin = "http://web.test") {
  const headers = new Headers({ host: "web.test", origin, "content-type": "application/json" });
  const pairs = Object.entries(cookies).map(([name, value]) => `${name}=${encodeURIComponent(value)}`);
  if (pairs.length) headers.set("cookie", pairs.join("; "));
  const request = new Request("http://web.test/session/x", { method: "POST", headers, body: JSON.stringify(body) });
  return handleSession(step, request, { url: "http://api.test/api", fetch: api.fetch });
}

function cookieValue(response: Response, name: string): string | undefined {
  const found = response.headers.getSetCookie().find((value) => value.startsWith(`${name}=`));
  return found ? decodeURIComponent(found.split(";")[0]!.slice(name.length + 1)) : undefined;
}

describe("sign-in through the web server (V3-04.01, V3-04.10)", () => {
  it("keeps every token out of the page through password, code and sign-out", async () => {
    const api = createFakeApi({ requireAuth: true });

    const first = await post(api, "sign-in", { email: CREDENTIALS.email, password: CREDENTIALS.password });
    expect(first.status).toBe(200);
    const firstBody = await first.text();
    expect(JSON.parse(firstBody)).toEqual({ status: "MFA_REQUIRED", methods: ["TOTP", "RECOVERY_CODE"] });
    expect(firstBody).not.toContain("mfa-");
    const mfa = cookieValue(first, MFA_COOKIE)!;
    expect(mfa).toMatch(/^mfa-/);
    expect(first.headers.getSetCookie()[0]).toMatch(/HttpOnly; SameSite=Strict/);

    const second = await post(api, "verify", { code: CREDENTIALS.code }, { [MFA_COOKIE]: mfa });
    expect(second.status).toBe(204);
    const access = cookieValue(second, ACCESS_COOKIE)!;
    const refresh = cookieValue(second, REFRESH_COOKIE)!;
    expect(api.accessTokens.has(access)).toBe(true);
    expect(cookieValue(second, MFA_COOKIE)).toBe("");

    const out = await post(api, "sign-out", {}, { [REFRESH_COOKIE]: refresh });
    expect(out.status).toBe(204);
    expect(api.refreshTokens.has(refresh)).toBe(false);
    expect(out.headers.getSetCookie().every((value) => value.includes("Max-Age=0"))).toBe(true);
  });

  it("enrols an authenticator app on first sign-in and shows recovery codes once", async () => {
    const api = createFakeApi();
    api.state.mfaEnrolled = false;
    const first = await post(api, "sign-in", { email: CREDENTIALS.email, password: CREDENTIALS.password });
    expect((await first.json()).status).toBe("MFA_ENROLMENT_REQUIRED");
    const cookies = { [MFA_COOKIE]: cookieValue(first, MFA_COOKIE)! };

    const enrol = await post(api, "enrol", {}, cookies);
    expect((await enrol.json()).otpauth_uri).toMatch(/^otpauth:\/\/totp\//);

    const wrong = await post(api, "enrol-confirm", { code: "000000" }, cookies);
    expect(wrong.status).toBe(422);
    expect(wrong.headers.getSetCookie()).toHaveLength(0);

    const done = await post(api, "enrol-confirm", { code: CREDENTIALS.code }, cookies);
    const body = await done.text();
    expect(JSON.parse(body).recovery_codes).toHaveLength(4);
    expect(body).not.toMatch(/access-|refresh-/);
    expect(cookieValue(done, ACCESS_COOKIE)).toMatch(/^access-/);
  });

  it("passes a wrong password on as the API's one generic refusal and sets no cookie", async () => {
    const api = createFakeApi();
    const response = await post(api, "sign-in", { email: CREDENTIALS.email, password: "wrong" });
    expect(response.status).toBe(401);
    expect((await response.json()).code).toBe("UNAUTHENTICATED");
    expect(response.headers.getSetCookie()).toHaveLength(0);
  });

  it("refuses the second step when the first has expired, and refuses other sites", async () => {
    const api = createFakeApi();
    expect((await post(api, "verify", { code: CREDENTIALS.code })).status).toBe(401);
    const forged = await post(api, "sign-in", { email: CREDENTIALS.email, password: CREDENTIALS.password }, {}, "https://evil.example");
    expect(forged.status).toBe(403);
    expect(api.requests).toHaveLength(0);
  });

  it("names the device for the list of sessions", () => {
    expect(deviceName("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/140.0 Safari/537.36")).toBe("Chrome on Windows");
    expect(deviceName("Mozilla/5.0 (iPhone; CPU iPhone OS 19_0) AppleWebKit/605.1.15 Version/19.0 Mobile Safari/604.1")).toBe("Safari on iOS");
    expect(deviceName(null)).toBe("Browser");
  });
});
