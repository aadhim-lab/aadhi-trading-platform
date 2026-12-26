import { isProblem, type Problem, type Schemas } from "@aadhi/contracts";
import { problemResponse } from "./problem";
import {
  MFA_COOKIE,
  ORGANIZATION_COOKIE,
  REFRESH_COOKIE,
  clearedSessionCookies,
  cookie,
  readToken,
  sameOrigin,
  sessionCookies,
} from "./session";
import { upstreamClient, type Upstream } from "./upstream";

/**
 * Sign-in, as the web server performs it for the browser (the routes under /session).
 *
 * The API returns tokens as JSON. This module is the only place that sees them: it puts
 * them in httpOnly cookies and gives the page nothing but what it must show. The token
 * that links the password step to the second step is kept in a cookie the same way.
 */

/** What the page learns after the password step. */
export interface SignInStep {
  status: Schemas["SignInResult"]["status"];
  methods: Schemas["MfaMethod"][];
}

/** Where the page sends the person: their organization's own sign-in. */
export interface OrganizationStep {
  authorization_url: string;
}

/** What the page learns after confirming a new authenticator app. Shown once. */
export interface EnrolmentDone {
  recovery_codes: string[];
}

/** On a refusal of the second step: the link to the first step is gone. A wrong code leaves it good. */
export const SIGN_IN_EXPIRED = "SIGN_IN_EXPIRED";

type Call<T> = { data?: T; error?: unknown; response: Response };

function json(body: unknown, status: number, cookies: string[] = []): Response {
  const headers = new Headers({ "Content-Type": "application/json", "Cache-Control": "no-store" });
  for (const value of cookies) headers.append("Set-Cookie", value);
  return new Response(body === null ? null : JSON.stringify(body), { status, headers });
}

/** Pass an API refusal on to the page unchanged, so it shows the server's own reason. */
function refusal(call: Call<unknown>, requestId: string, cookies: string[] = []): Response {
  const problem: Problem | null = isProblem(call.error) ? call.error : null;
  if (!problem) {
    return problemResponse(502, "DEPENDENCY_UNAVAILABLE", "Unexpected answer", "The API gave an unexpected answer.", requestId);
  }
  const headers = new Headers({ "Content-Type": "application/problem+json", "Cache-Control": "no-store" });
  const retryAfter = call.response.headers.get("retry-after");
  if (retryAfter) headers.set("Retry-After", retryAfter);
  for (const value of cookies) headers.append("Set-Cookie", value);
  return new Response(JSON.stringify(problem), { status: call.response.status, headers });
}

async function readBody(request: Request): Promise<Record<string, unknown>> {
  try {
    const body: unknown = await request.json();
    return typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

const text = (value: unknown): string => (typeof value === "string" ? value : "");

/** "Chrome on Windows", for the list of signed-in devices. */
export function deviceName(userAgent: string | null): string {
  const agent = userAgent ?? "";
  const browser = /Edg\//.test(agent)
    ? "Edge"
    : /Firefox\//.test(agent)
      ? "Firefox"
      : /Chrome\//.test(agent)
        ? "Chrome"
        : /Safari\//.test(agent)
          ? "Safari"
          : "Browser";
  const system = /Android/.test(agent)
    ? "Android"
    : /iPhone|iPad/.test(agent)
      ? "iOS"
      : /Windows/.test(agent)
        ? "Windows"
        : /Mac OS X/.test(agent)
          ? "macOS"
          : /Linux/.test(agent)
            ? "Linux"
            : null;
  return system ? `${browser} on ${system}` : browser;
}

type Step = "sign-in" | "organization-start" | "organization-finish" | "enrol" | "enrol-confirm" | "verify" | "sign-out";

export async function handleSession(step: Step, request: Request, upstream: Upstream): Promise<Response> {
  const requestId = request.headers.get("x-request-id") ?? crypto.randomUUID();
  if (!sameOrigin(request)) {
    return problemResponse(403, "FORBIDDEN", "Cross-site request refused", "Sign-in is accepted only from this site.", requestId);
  }
  const api = upstreamClient(upstream);
  if (!api) {
    return problemResponse(503, "DEPENDENCY_UNAVAILABLE", "API not configured", "The web server has no API address.", requestId);
  }
  const cookies = request.headers.get("cookie");
  const mfaToken = readToken(cookies, MFA_COOKIE);
  const expired = () =>
    problemResponse(401, "UNAUTHENTICATED", "Sign-in expired", "That took too long. Start again.", requestId, [SIGN_IN_EXPIRED]);

  try {
    switch (step) {
      case "sign-in": {
        const body = await readBody(request);
        const call = await api.POST("/v1/auth/sign-in", {
          body: {
            email: text(body.email),
            password: text(body.password),
            device_name: deviceName(request.headers.get("user-agent")),
          },
        });
        if (!call.data) return refusal(call, requestId);
        const page: SignInStep = { status: call.data.status, methods: call.data.methods };
        return json(page, 200, [cookie(MFA_COOKIE, call.data.mfa_token, call.data.mfa_token_expires_in)]);
      }
      case "organization-start": {
        const body = await readBody(request);
        const call = await api.POST("/v1/auth/organization/start", {
          body: {
            organization_code: text(body.organization_code),
            device_name: deviceName(request.headers.get("user-agent")),
          },
        });
        if (!call.data) return refusal(call, requestId);
        const page: OrganizationStep = { authorization_url: call.data.authorization_url };
        return json(page, 200, [cookie(ORGANIZATION_COOKIE, call.data.sign_in_token, call.data.sign_in_token_expires_in)]);
      }
      case "organization-finish": {
        const signInToken = readToken(cookies, ORGANIZATION_COOKIE);
        if (!signInToken) return expired();
        const body = await readBody(request);
        const call = await api.POST("/v1/auth/organization/finish", {
          body: { sign_in_token: signInToken, provider_id: text(body.provider_id), code: text(body.code), state: text(body.state) },
        });
        // It works once, whatever comes of it.
        const used = cookie(ORGANIZATION_COOKIE, "", 0);
        if (!call.data) return refusal(call, requestId, [used]);
        const page: SignInStep = { status: call.data.status, methods: call.data.methods };
        return json(page, 200, [used, cookie(MFA_COOKIE, call.data.mfa_token, call.data.mfa_token_expires_in)]);
      }
      case "enrol": {
        if (!mfaToken) return expired();
        const call = await api.POST("/v1/auth/mfa/totp", { body: { mfa_token: mfaToken } });
        return call.data ? json(call.data, 200) : refusal(call, requestId);
      }
      case "enrol-confirm": {
        if (!mfaToken) return expired();
        const body = await readBody(request);
        const call = await api.POST("/v1/auth/mfa/totp/confirm", {
          body: { mfa_token: mfaToken, code: text(body.code) },
        });
        if (!call.data) return refusal(call, requestId);
        const page: EnrolmentDone = { recovery_codes: call.data.recovery_codes };
        return json(page, 200, sessionCookies(call.data.tokens));
      }
      case "verify": {
        if (!mfaToken) return expired();
        const body = await readBody(request);
        const recovery = text(body.recovery_code);
        const call = await api.POST("/v1/auth/mfa/verify", {
          body: recovery ? { mfa_token: mfaToken, recovery_code: recovery } : { mfa_token: mfaToken, code: text(body.code) },
        });
        return call.data ? json(null, 204, sessionCookies(call.data)) : refusal(call, requestId);
      }
      case "sign-out": {
        const refreshToken = readToken(cookies, REFRESH_COOKIE);
        if (refreshToken) {
          // Best effort: the cookies are cleared whether or not the API hears about it.
          await api.POST("/v1/auth/sign-out", { body: { refresh_token: refreshToken } }).catch(() => undefined);
        }
        return json(null, 204, clearedSessionCookies());
      }
    }
  } catch {
    return problemResponse(503, "DEPENDENCY_UNAVAILABLE", "API unavailable", "The API did not answer. Try again shortly.", requestId);
  }
}
