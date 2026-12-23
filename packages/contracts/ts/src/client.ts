import createClient, { type Client, type Middleware } from "openapi-fetch";
import type { components, paths } from "./generated/schema";

export type Schemas = components["schemas"];
export type Problem = Schemas["Problem"];
export type ErrorCode = Schemas["ErrorCode"];
export type ApiClient = Client<paths>;

export interface ApiClientOptions {
  /** Base URL of the API, for example https://quant.aadhi.io/api */
  baseUrl: string;
  /** Returns the current access token, or null when signed out. Never store broker keys here. */
  getAccessToken?: () => string | null | Promise<string | null>;
  /** Called for every problem response, for example to sign the user out on UNAUTHENTICATED. */
  onProblem?: (problem: Problem, response: Response) => void;
  fetch?: typeof globalThis.fetch;
}

/**
 * A new idempotency key. Create one per user action (one tap on "Place order") and send the
 * same key again when retrying that action, so a retry can never place a second order.
 */
export function newIdempotencyKey(): string {
  return `web-${globalThis.crypto.randomUUID()}`;
}

/** Error thrown by `unwrap` when the API answers with a problem document. */
export class ApiProblemError extends Error {
  constructor(
    readonly problem: Problem,
    readonly status: number,
  ) {
    super(problem.detail ?? problem.title);
    this.name = "ApiProblemError";
  }

  get code(): ErrorCode {
    return this.problem.code;
  }
}

/**
 * Typed client for the AADHI Quant AI API.
 *
 * - Adds the bearer token to every request.
 * - Every change needs an `Idempotency-Key` in `params.header`. The generated types make it
 *   a compile error to leave it out; use `newIdempotencyKey()` once per user action.
 * - Adds a request ID for support.
 */
export function createApiClient(options: ApiClientOptions): ApiClient {
  const client = createClient<paths>({
    baseUrl: options.baseUrl,
    ...(options.fetch ? { fetch: options.fetch } : {}),
  });
  const middleware: Middleware = {
    async onRequest({ request }) {
      const token = await options.getAccessToken?.();
      if (token) request.headers.set("Authorization", `Bearer ${token}`);
      if (!request.headers.has("X-Request-Id")) {
        request.headers.set("X-Request-Id", globalThis.crypto.randomUUID());
      }
      return request;
    },
    async onResponse({ response }) {
      if (!response.ok && options.onProblem) {
        const problem = await readProblem(response.clone());
        if (problem) options.onProblem(problem, response);
      }
      return response;
    },
  };
  client.use(middleware);
  return client;
}

async function readProblem(response: Response): Promise<Problem | null> {
  try {
    const body: unknown = await response.json();
    return isProblem(body) ? body : null;
  } catch {
    return null;
  }
}

export function isProblem(value: unknown): value is Problem {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as Problem).code === "string" &&
    typeof (value as Problem).status === "number" &&
    typeof (value as Problem).trace_id === "string"
  );
}

/** Return the data of a call or throw an ApiProblemError. */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || result.data === undefined) {
    if (isProblem(result.error)) throw new ApiProblemError(result.error, result.response.status);
    throw new ApiProblemError(
      {
        type: "about:blank",
        title: "Unexpected response",
        status: result.response.status,
        code: "INTERNAL",
        trace_id: result.response.headers.get("traceparent")?.split("-")[1] ?? "",
      },
      result.response.status,
    );
  }
  return result.data;
}
