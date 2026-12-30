import { isProblem } from "@aadhi/contracts";
import { problemResponse } from "./problem";
import { refreshOnce, type RefreshResult } from "./refresh";
import {
  ACCESS_COOKIE,
  REFRESH_COOKIE,
  clearedSessionCookies,
  readToken,
  sameOrigin,
  sessionCookies,
} from "./session";
import { TIMEOUT_MS, type Upstream } from "./upstream";

/**
 * Forwards a browser call on /api/v1/... to the API, adding the bearer token from the
 * session cookie. This is the only way the browser reaches the backend.
 *
 * What it guarantees:
 * - Only public /v1 paths are reachable. Internal service routes and the sign-in routes
 *   (which return tokens) are refused; sign-in goes through /session instead. So is the
 *   address for alerts of TradingView, which no page needs.
 * - A change (anything but GET or HEAD) must come from this site's own pages.
 * - Cookies never travel upstream and a token never travels back to the browser.
 * - An expired access token is renewed once, quietly, and the call carries on.
 * - Nothing is cached.
 */

const SEGMENT = /^[A-Za-z0-9][A-Za-z0-9._~-]*$/;
const REQUEST_HEADERS = ["accept", "content-type", "idempotency-key", "x-request-id", "if-match", "if-none-match"];
const RESPONSE_HEADERS = ["content-type", "x-request-id", "x-aadhi-simulated", "etag", "retry-after", "traceparent"];
const SAFE_METHODS = new Set(["GET", "HEAD"]);
const METHODS = new Set(["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]);
/** Token-returning routes. Only the web server may call them. */
const SERVER_ONLY = new Set(["sign-in", "mfa", "refresh", "sign-out"]);
/** TradingView sends its alerts to the API address, where the edge knows its addresses (record 0092). */
const ALERTS = "v1/signals/tradingview";
export const MAX_BODY_BYTES = 10 * 1024 * 1024;

async function isSignedOut(response: Response): Promise<boolean> {
  if (response.status !== 401) return false;
  try {
    const body: unknown = await response.clone().json();
    return isProblem(body) && body.code === "UNAUTHENTICATED";
  } catch {
    return true;
  }
}

export async function proxyApi(request: Request, path: readonly string[], upstream: Upstream): Promise<Response> {
  const requestId = request.headers.get("x-request-id") ?? crypto.randomUUID();
  const refuse = (status: number, code: Parameters<typeof problemResponse>[1], title: string, detail: string) =>
    problemResponse(status, code, title, detail, requestId);

  if (!METHODS.has(request.method)) {
    return refuse(405, "UNSUPPORTED_OPERATION", "Method not allowed", "This method is not supported.");
  }
  const reachable =
    path[0] === "v1" &&
    path.length >= 2 &&
    path.every((segment) => SEGMENT.test(segment)) &&
    !(path[1] === "auth" && SERVER_ONLY.has(path[2] ?? "")) &&
    path.join("/") !== ALERTS;
  if (!reachable) return refuse(404, "NOT_FOUND", "Not found", "There is no such API path.");
  if (!SAFE_METHODS.has(request.method) && !sameOrigin(request)) {
    return refuse(403, "FORBIDDEN", "Cross-site request refused", "Changes are accepted only from this site.");
  }
  if (!upstream.url) {
    return refuse(503, "DEPENDENCY_UNAVAILABLE", "API not configured", "The web server has no API address.");
  }

  const target = new URL(`${upstream.url.replace(/\/+$/, "")}/${path.join("/")}`);
  target.search = new URL(request.url).search;

  const headers = new Headers();
  for (const name of REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  headers.set("x-request-id", requestId);

  let body: ArrayBuffer | undefined;
  if (!SAFE_METHODS.has(request.method)) {
    if (Number(request.headers.get("content-length") ?? "0") > MAX_BODY_BYTES) {
      return refuse(413, "VALIDATION_FAILED", "Request too large", "The request body is too large.");
    }
    body = await request.arrayBuffer();
    if (body.byteLength > MAX_BODY_BYTES) {
      return refuse(413, "VALIDATION_FAILED", "Request too large", "The request body is too large.");
    }
  }

  const cookies = request.headers.get("cookie");
  const refreshToken = readToken(cookies, REFRESH_COOKIE);
  let accessToken = readToken(cookies, ACCESS_COOKIE);
  let refreshed: RefreshResult | undefined;

  const unavailable = () =>
    // The outcome of a change is unknown here. The browser repeats it with the same
    // idempotency key, so a repeat can never act twice.
    refuse(503, "DEPENDENCY_UNAVAILABLE", "API unavailable", "The API did not answer. Try again shortly.");

  const renew = async (): Promise<void> => {
    refreshed = await refreshOnce(refreshToken!, upstream);
    accessToken = refreshed !== null && refreshed !== "unavailable" ? refreshed.access_token : null;
  };

  const send = async (): Promise<Response | null> => {
    if (accessToken) headers.set("authorization", `Bearer ${accessToken}`);
    else headers.delete("authorization");
    try {
      return await (upstream.fetch ?? globalThis.fetch)(target, {
        method: request.method,
        headers,
        ...(body !== undefined && body.byteLength > 0 ? { body } : {}),
        redirect: "manual",
        cache: "no-store",
        signal: AbortSignal.timeout(TIMEOUT_MS),
      });
    } catch {
      return null;
    }
  };

  if (!accessToken && refreshToken) {
    await renew();
    if (refreshed === "unavailable") return unavailable();
  }
  let answer = await send();
  if (answer === null) return unavailable();
  // Refused as signed out: the call did nothing, so renewing and sending it again is safe.
  if (refreshToken && refreshed === undefined && (await isSignedOut(answer))) {
    await renew();
    if (refreshed === "unavailable") return unavailable();
    if (accessToken) {
      answer = await send();
      if (answer === null) return unavailable();
    }
  }

  // An access token lists the accounts its holder may use. A token issued before an account
  // was created does not list it, so renew now: the next call can then use the new account.
  const createdAccount = request.method === "POST" && path.length === 2 && path[1] === "accounts" && answer.status === 201;
  if (createdAccount && refreshToken && refreshed === undefined) {
    await renew();
    // The account exists either way. If renewal could not be done now, the old token stays.
    if (refreshed === "unavailable") refreshed = undefined;
  }

  const out = new Headers({ "Cache-Control": "no-store" });
  for (const name of RESPONSE_HEADERS) {
    const value = answer.headers.get(name);
    if (value !== null) out.set(name, value);
  }
  if (!out.has("x-request-id")) out.set("x-request-id", requestId);
  if (refreshed === null) for (const value of clearedSessionCookies()) out.append("Set-Cookie", value);
  else if (refreshed !== undefined && refreshed !== "unavailable") {
    for (const value of sessionCookies(refreshed)) out.append("Set-Cookie", value);
  }
  const empty = answer.status === 204 || answer.status === 304 || request.method === "HEAD";
  return new Response(empty ? null : answer.body, { status: answer.status, headers: out });
}
