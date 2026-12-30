// @vitest-environment node
import { beforeEach, describe, expect, it } from "vitest";
import { proxyApi } from "@/lib/server/api-proxy";
import { forgetRefreshes } from "@/lib/server/refresh";
import { ACCESS_COOKIE, REFRESH_COOKIE } from "@/lib/server/session";
import { createFakeApi, type FakeApi } from "../support/fake-api";

const UPSTREAM = "http://api.test/api";

function browser(path: string, init: RequestInit & { cookies?: Record<string, string> } = {}): Request {
  const headers = new Headers(init.headers);
  headers.set("host", "web.test");
  if (init.cookies) {
    headers.set("cookie", Object.entries(init.cookies).map(([name, value]) => `${name}=${value}`).join("; "));
  }
  if (init.method && init.method !== "GET" && !headers.has("origin")) headers.set("origin", "http://web.test");
  return new Request(`http://web.test/api/${path}`, { ...init, headers });
}

function call(api: FakeApi, path: string, init?: Parameters<typeof browser>[1]): Promise<Response> {
  return proxyApi(browser(path, init), path.split("?")[0]!.split("/"), { url: UPSTREAM, fetch: api.fetch });
}

/** A signed-in stand-in API and the two tokens a browser would hold in cookies. */
function signedIn(): { api: FakeApi; access: string; refresh: string } {
  const api = createFakeApi({ requireAuth: true });
  api.accessTokens.add("access-1");
  api.refreshTokens.add("refresh-1");
  return { api, access: "access-1", refresh: "refresh-1" };
}

beforeEach(() => forgetRefreshes());

describe("API forwarding (V3-04.10: secure sessions, tokens never in the browser)", () => {
  it("adds the bearer token from the session cookie and never forwards the cookie itself", async () => {
    const { api, access } = signedIn();
    const response = await call(api, "v1/me", { cookies: { [ACCESS_COOKIE]: access, other: "x" } });
    expect(response.status).toBe(200);
    const seen = api.requests.at(-1)!;
    expect(seen.headers.get("authorization")).toBe(`Bearer ${access}`);
    expect(seen.headers.get("cookie")).toBeNull();
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(response.headers.get("x-aadhi-simulated")).toBe("true");
    expect(response.headers.get("set-cookie")).toBeNull();
  });

  it("forwards the idempotency key and the query string unchanged", async () => {
    const { api, access } = signedIn();
    await call(api, "v1/orders?account_id=acc_1&limit=5", { cookies: { [ACCESS_COOKIE]: access } });
    expect(api.requests.at(-1)!.query.get("limit")).toBe("5");
    await call(api, "v1/risk/halts", {
      method: "POST",
      cookies: { [ACCESS_COOKIE]: access },
      headers: { "content-type": "application/json", "idempotency-key": "web-0123456789abcdef" },
      body: JSON.stringify({ scope: "TENANT", reason: "test" }),
    });
    expect(api.requests.at(-1)!.headers.get("idempotency-key")).toBe("web-0123456789abcdef");
    expect(api.state.halts).toHaveLength(1);
  });

  it.each(["internal/v1/risk/reservations", "v1/../internal/v1/service-tokens", "v1", "v2/me", "v1/%2e%2e/x", "v1/signals/tradingview"])(
    "refuses the path %s without calling the API",
    async (path) => {
      const { api, access } = signedIn();
      const response = await proxyApi(browser("x", { cookies: { [ACCESS_COOKIE]: access } }), path.split("/"), {
        url: UPSTREAM,
        fetch: api.fetch,
      });
      expect(response.status).toBe(404);
      expect(api.requests).toHaveLength(0);
    },
  );

  it.each(["v1/auth/sign-in", "v1/auth/refresh", "v1/auth/mfa/verify", "v1/auth/sign-out"])(
    "keeps the token-returning route %s out of the browser's reach",
    async (path) => {
      const { api } = signedIn();
      const response = await call(api, path, { method: "POST", body: "{}" });
      expect(response.status).toBe(404);
      expect(api.requests).toHaveLength(0);
    },
  );

  it("refuses a change that comes from another site", async () => {
    const { api, access } = signedIn();
    for (const headers of [{ origin: "https://evil.example" }, { origin: "http://web.test", "sec-fetch-site": "cross-site" }]) {
      const response = await call(api, "v1/risk/halts", {
        method: "POST",
        cookies: { [ACCESS_COOKIE]: access },
        headers: { ...headers, "idempotency-key": "web-0123456789abcdef" },
        body: JSON.stringify({ scope: "TENANT", reason: "forged" }),
      });
      expect(response.status).toBe(403);
      expect((await response.json()).code).toBe("FORBIDDEN");
    }
    expect(api.requests).toHaveLength(0);
    expect(api.state.halts).toHaveLength(0);
  });

  it("renews an expired access token once and carries on, setting httpOnly cookies", async () => {
    const { api, refresh } = signedIn();
    const response = await call(api, "v1/me", { cookies: { [REFRESH_COOKIE]: refresh } });
    expect(response.status).toBe(200);
    const cookies = response.headers.getSetCookie();
    expect(cookies.some((value) => value.startsWith(`${ACCESS_COOKIE}=access-`))).toBe(true);
    expect(cookies.some((value) => value.startsWith(`${REFRESH_COOKIE}=refresh-`))).toBe(true);
    for (const value of cookies) expect(value).toMatch(/HttpOnly; SameSite=Strict/);
    expect(await response.text()).not.toMatch(/access-|refresh-/);
  });

  it("renews the session after an account is created, so the new token covers the new account", async () => {
    const { api, access, refresh } = signedIn();
    const response = await call(api, "v1/accounts", {
      method: "POST",
      cookies: { [ACCESS_COOKIE]: access, [REFRESH_COOKIE]: refresh },
      headers: { "content-type": "application/json", "idempotency-key": "web-0123456789abcdef" },
      body: JSON.stringify({ name: "History", kind: "IMPORTED", base_currency: "INR", broker: "zerodha" }),
    });
    expect(response.status).toBe(201);
    expect(api.refreshCalls).toBe(1);
    const cookies = response.headers.getSetCookie();
    expect(cookies.some((value) => value.startsWith(`${ACCESS_COOKIE}=access-`))).toBe(true);
    expect(cookies.some((value) => value.startsWith(`${REFRESH_COOKIE}=refresh-`))).toBe(true);
    expect(((await response.json()) as { name: string }).name).toBe("History");
  });

  it("shares one renewal between calls made at the same time, so the session is not revoked", async () => {
    const { api, refresh } = signedIn();
    const responses = await Promise.all(
      ["v1/me", "v1/accounts", "v1/risk/halts", "v1/sessions"].map((path) =>
        call(api, path, { cookies: { [REFRESH_COOKIE]: refresh } }),
      ),
    );
    expect(responses.map((response) => response.status)).toEqual([200, 200, 200, 200]);
    expect(api.refreshCalls).toBe(1);
  });

  it("renews and repeats a call the API refused as signed out", async () => {
    const { api, refresh } = signedIn();
    const response = await call(api, "v1/me", { cookies: { [ACCESS_COOKIE]: "stale", [REFRESH_COOKIE]: refresh } });
    expect(response.status).toBe(200);
    expect(api.requests.filter((item) => item.path === "/v1/me")).toHaveLength(2);
  });

  it("clears the cookies when the session has ended", async () => {
    const { api } = signedIn();
    const response = await call(api, "v1/me", { cookies: { [REFRESH_COOKIE]: "revoked" } });
    expect(response.status).toBe(401);
    const cookies = response.headers.getSetCookie();
    expect(cookies.filter((value) => value.includes("Max-Age=0"))).toHaveLength(3);
  });

  it("does not treat a request for a fresh second-step code as a signed-out session", async () => {
    const { api, access, refresh } = signedIn();
    api.failNext("GET", "/v1/members", { status: 401, code: "MFA_REQUIRED", reason_codes: ["STEP_UP_REQUIRED"] });
    const response = await call(api, "v1/members", { cookies: { [ACCESS_COOKIE]: access, [REFRESH_COOKIE]: refresh } });
    expect(response.status).toBe(401);
    expect((await response.json()).code).toBe("MFA_REQUIRED");
    expect(api.refreshCalls).toBe(0);
  });

  it("answers with a problem document, and does not repeat a change, when the API is down", async () => {
    let calls = 0;
    const down = (() => {
      calls += 1;
      return Promise.reject(new Error("connection refused"));
    }) as typeof fetch;
    const response = await proxyApi(
      browser("v1/risk/halts", {
        method: "POST",
        cookies: { [ACCESS_COOKIE]: "a" },
        headers: { "idempotency-key": "web-0123456789abcdef" },
        body: "{}",
      }),
      ["v1", "risk", "halts"],
      { url: UPSTREAM, fetch: down },
    );
    expect(response.status).toBe(503);
    expect(response.headers.get("content-type")).toBe("application/problem+json");
    expect((await response.json()).code).toBe("DEPENDENCY_UNAVAILABLE");
    expect(calls).toBe(1);
  });
});
