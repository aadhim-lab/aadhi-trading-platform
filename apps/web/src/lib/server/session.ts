import type { Schemas } from "@aadhi/contracts";

/**
 * Session cookies. Tokens live only in httpOnly cookies that page scripts cannot read;
 * the browser never holds a token in JavaScript and no broker credential ever reaches it.
 */
const secure = process.env.NODE_ENV === "production";

/** The __Host- prefix makes the browser refuse the cookie unless it is Secure, host-only and Path=/. */
const prefix = secure ? "__Host-" : "";
export const ACCESS_COOKIE = `${prefix}aq_access`;
export const REFRESH_COOKIE = `${prefix}aq_refresh`;
/** Holds the short-lived token between the password step and the second step of sign-in. */
export const MFA_COOKIE = `${prefix}aq_mfa`;

/** Holds the token that ties an organization's answer to the browser that asked for it. */
export const ORGANIZATION_COOKIE = `${prefix}aq_org`;

/** Read one cookie from a Cookie header without trusting its shape. */
export function readCookie(header: string | null, name: string): string | null {
  if (!header) return null;
  for (const part of header.split(";")) {
    const index = part.indexOf("=");
    if (index === -1) continue;
    if (part.slice(0, index).trim() === name) {
      const value = part.slice(index + 1).trim();
      return value === "" ? null : value;
    }
  }
  return null;
}

/** A Set-Cookie value. Always httpOnly, SameSite=Strict and host-only; Secure in production. */
export function cookie(name: string, value: string, maxAgeSeconds: number): string {
  const parts = [
    `${name}=${encodeURIComponent(value)}`,
    "Path=/",
    `Max-Age=${Math.max(0, Math.floor(maxAgeSeconds))}`,
    "HttpOnly",
    "SameSite=Strict",
  ];
  if (secure) parts.push("Secure");
  return parts.join("; ");
}

export function readToken(header: string | null, name: string): string | null {
  const raw = readCookie(header, name);
  if (raw === null) return null;
  try {
    return decodeURIComponent(raw);
  } catch {
    return null;
  }
}

/**
 * The access cookie expires a little before the token does, so the server refreshes
 * ahead of time instead of sending a token that is about to be refused.
 */
const ACCESS_MARGIN_SECONDS = 20;

export function sessionCookies(tokens: Schemas["TokenPair"]): string[] {
  return [
    cookie(ACCESS_COOKIE, tokens.access_token, Math.max(1, tokens.expires_in - ACCESS_MARGIN_SECONDS)),
    cookie(REFRESH_COOKIE, tokens.refresh_token, tokens.refresh_expires_in),
    cookie(MFA_COOKIE, "", 0),
  ];
}

export function clearedSessionCookies(): string[] {
  return [cookie(ACCESS_COOKIE, "", 0), cookie(REFRESH_COOKIE, "", 0), cookie(MFA_COOKIE, "", 0)];
}

/** True when a request for a change comes from this site's own pages. */
export function sameOrigin(request: Request): boolean {
  const site = request.headers.get("sec-fetch-site");
  if (site !== null && site !== "same-origin") return false;
  const origin = request.headers.get("origin");
  if (origin === null) return site === "same-origin";
  const host = request.headers.get("x-forwarded-host") ?? request.headers.get("host");
  try {
    return host !== null && new URL(origin).host === host;
  } catch {
    return false;
  }
}
