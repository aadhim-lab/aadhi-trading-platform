import { describe, expect, expectTypeOf, it } from "vitest";
import {
  ApiProblemError,
  createApiClient,
  newIdempotencyKey,
  OPERATIONS,
  TOPICS,
  unwrap,
  type EventEnvelope,
  type Schemas,
} from "../src/index";

function recordingFetch(status: number, body: unknown, contentType = "application/json") {
  const calls: Request[] = [];
  const fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push(new Request(input, init));
    return new Response(JSON.stringify(body), { status, headers: { "content-type": contentType } });
  };
  return { calls, fetch: fetch as typeof globalThis.fetch };
}

const order: Schemas["OrderRequest"] = {
  account_id: "acc_01jg2m4t6y8a0c2e4g6j8m0p2r",
  instrument_id: "ins_01jg2m4t6y8a0c2e4g6j8m0p2r",
  side: "BUY",
  type: "LIMIT",
  quantity: "10",
  limit_price: "100.05",
  time_in_force: "DAY",
  client_order_id: "client-0001",
};

describe("generated types", () => {
  it("keeps money and quantities as strings, never numbers", () => {
    expectTypeOf<Schemas["Money"]["amount"]>().toEqualTypeOf<string>();
    expectTypeOf<Schemas["OrderRequest"]["quantity"]>().toEqualTypeOf<string>();
    expectTypeOf<Schemas["Quote"]["bid"]>().toEqualTypeOf<string | null | undefined>();
  });
  it("marks results as simulated and has no tenant in request bodies", () => {
    expectTypeOf<Schemas["Order"]["simulated"]>().toEqualTypeOf<boolean>();
    expectTypeOf<Schemas["Portfolio"]["simulated"]>().toEqualTypeOf<boolean>();
    expectTypeOf<Schemas["OrderRequest"]>().not.toHaveProperty("tenant_id");
  });
  it("types event payloads by topic", () => {
    expectTypeOf<EventEnvelope<"trade.fill/v1">["payload"]>().toEqualTypeOf<Schemas["Fill"]>();
    expect(TOPICS["order.state/v1"].owner).toBe("oms");
    expect(TOPICS["risk.halt/v1"].payload).toBe("Halt");
  });
  it("lists every operation with its owner", () => {
    const ids = OPERATIONS.map((op) => op.operation_id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(ids).toContain("createHalt");
    expect(OPERATIONS.filter((op) => op.public).map((op) => op.operation_id).sort()).toEqual([
      // Sign-in operations are public because they are how a person gets a token (ADR 0012).
      "acceptInvitation",
      "confirmTotpEnrolment",
      // Signing in through an organization's own provider (ADR 0065).
      "finishOrganizationSignIn",
      // What a person agrees to before they have an account (ADR 0045).
      "getBetaNotice",
      "getBrand",
      "getJwks",
      // A signal from outside carries a signature in place of a sign-in (ADR 0067).
      "ingestSignal",
      // TradingView cannot sign: the secret address of the source is the sign-in (ADR 0092).
      "ingestTradingViewAlert",
      "issueServiceToken",
      "listPassportKeys",
      "refreshSession",
      "signIn",
      "signOut",
      "startOrganizationSignIn",
      "startTotpEnrolment",
      "verifyMfa",
      // Whoever is given a record can have it checked (ADR 0091).
      "verifyPassportManifest",
    ]);
  });
});

describe("api client", () => {
  it("sends the token, the idempotency key and a request id on changes", async () => {
    const { calls, fetch } = recordingFetch(202, {});
    const api = createApiClient({ baseUrl: "https://example.test/api", getAccessToken: () => "tok", fetch });
    await api.POST("/v1/orders", { body: order, params: { header: { "Idempotency-Key": newIdempotencyKey() } } });
    const request = calls[0]!;
    expect(request.url).toBe("https://example.test/api/v1/orders");
    expect(request.headers.get("Authorization")).toBe("Bearer tok");
    expect(request.headers.get("Idempotency-Key")).toMatch(/^web-[0-9a-f-]{36}$/);
    expect(request.headers.get("X-Request-Id")).toBeTruthy();
    expect(await request.json()).toMatchObject({ quantity: "10", limit_price: "100.05" });
  });
  it("makes a change without an idempotency key a compile error", () => {
    const api = createApiClient({ baseUrl: "https://example.test/api", fetch: recordingFetch(202, {}).fetch });
    // @ts-expect-error Idempotency-Key is required on every change
    void api.POST("/v1/orders", { body: order });
  });
  it("sends the same key again on a retry", async () => {
    const { calls, fetch } = recordingFetch(202, {});
    const api = createApiClient({ baseUrl: "https://example.test/api", fetch });
    const key = "user-action-0123456789";
    await api.POST("/v1/orders", { body: order, params: { header: { "Idempotency-Key": key } } });
    await api.POST("/v1/orders", { body: order, params: { header: { "Idempotency-Key": key } } });
    expect(calls.map((c) => c.headers.get("Idempotency-Key"))).toEqual([key, key]);
    expect(calls[0]!.headers.has("Authorization")).toBe(false);
  });
  it("needs no idempotency key on reads", async () => {
    const { calls, fetch } = recordingFetch(200, { items: [] });
    const api = createApiClient({ baseUrl: "https://example.test/api", fetch });
    const result = await api.GET("/v1/orders", { params: { query: { limit: 10 } } });
    expect(calls[0]!.headers.has("Idempotency-Key")).toBe(false);
    expect(unwrap(result)).toEqual({ items: [] });
  });
  it("turns problem responses into typed errors", async () => {
    const problem = {
      type: "https://quant.aadhi.io/problems/live-trading-disabled",
      title: "Live trading is disabled",
      status: 403,
      code: "LIVE_TRADING_DISABLED",
      trace_id: "abc",
    };
    const { fetch } = recordingFetch(403, problem, "application/problem+json");
    const seen: string[] = [];
    const api = createApiClient({
      baseUrl: "https://example.test/api",
      fetch,
      onProblem: (p) => seen.push(p.code),
    });
    const result = await api.POST("/v1/orders", {
      body: order,
      params: { header: { "Idempotency-Key": newIdempotencyKey() } },
    });
    expect(seen).toEqual(["LIVE_TRADING_DISABLED"]);
    expect(() => unwrap(result)).toThrow(ApiProblemError);
    try {
      unwrap(result);
    } catch (error) {
      expect((error as ApiProblemError).code).toBe("LIVE_TRADING_DISABLED");
      expect((error as ApiProblemError).status).toBe(403);
    }
  });
});
