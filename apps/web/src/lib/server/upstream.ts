import { createApiClient, type ApiClient } from "@aadhi/contracts";

export interface Upstream {
  /** Base URL of the API, for example http://gateway:8080/api. Read from AADHI_API_URL. */
  url: string | undefined;
  fetch?: typeof globalThis.fetch;
}

export const TIMEOUT_MS = 20_000;

export function defaultUpstream(): Upstream {
  return { url: process.env.AADHI_API_URL };
}

/** The typed client the web server uses to call the API itself, for sign-in and refresh. */
export function upstreamClient(upstream: Upstream): ApiClient | null {
  if (!upstream.url) return null;
  const send = upstream.fetch ?? globalThis.fetch;
  return createApiClient({
    baseUrl: upstream.url.replace(/\/+$/, ""),
    fetch: (request) => send(request, { cache: "no-store", signal: AbortSignal.timeout(TIMEOUT_MS) }),
  });
}
