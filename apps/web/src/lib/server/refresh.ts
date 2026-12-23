import type { Schemas } from "@aadhi/contracts";
import { upstreamClient, type Upstream } from "./upstream";

type Tokens = Schemas["TokenPair"];
/** New tokens, `null` when the session has ended, or "unavailable" when the API did not answer. */
export type RefreshResult = Tokens | null | "unavailable";

/**
 * Refresh tokens are single use: sending an old one again revokes the whole session. A page
 * often makes several calls at once, all carrying the same old token, so every call for one
 * token shares one refresh, and its answer is kept briefly for calls already on their way.
 *
 * This holds for one web server process, which is how the beta runs. Running several needs
 * a shared lock (Redis) here first.
 */
const KEEP_MS = 60_000;
const refreshes = new Map<string, { result: Promise<RefreshResult>; at: number }>();

export function refreshOnce(refreshToken: string, upstream: Upstream, now = Date.now()): Promise<RefreshResult> {
  for (const [token, entry] of refreshes) {
    if (now - entry.at > KEEP_MS) refreshes.delete(token);
  }
  const known = refreshes.get(refreshToken);
  if (known) return known.result;

  const result = exchange(refreshToken, upstream);
  refreshes.set(refreshToken, { result, at: now });
  // An outage is not remembered, so the next call tries again.
  void result.then((value) => {
    if (value === "unavailable") refreshes.delete(refreshToken);
  });
  return result;
}

async function exchange(refreshToken: string, upstream: Upstream): Promise<RefreshResult> {
  const client = upstreamClient(upstream);
  if (!client) return "unavailable";
  try {
    const { data, response } = await client.POST("/v1/auth/refresh", { body: { refresh_token: refreshToken } });
    if (data) return data;
    return response.status >= 500 || response.status === 429 ? "unavailable" : null;
  } catch {
    return "unavailable";
  }
}

/** For tests. */
export function forgetRefreshes(): void {
  refreshes.clear();
}
