import type { Schemas } from "@aadhi/contracts";

export type SignedRecord = Schemas["PassportManifest"];

/** What the service takes from somebody without an account. */
export const MAX_RECORD_BYTES = 512 * 1024;

/** The record in a file, or null when the file is something else. Whether it is genuine is for the service to say. */
export function readRecord(text: string): SignedRecord | null {
  let found: unknown;
  try {
    found = JSON.parse(text);
  } catch {
    return null;
  }
  if (typeof found !== "object" || found === null || !("manifest_version" in found) || !("events" in found)) return null;
  return Array.isArray(found.events) ? (found as SignedRecord) : null;
}

/** The line a price provider's terms require on every copy, when the signed record carries it. */
export function noticeOf(record: SignedRecord): string | null {
  for (const { payload } of record.events) {
    if (typeof payload.sharing_notice === "string" && payload.sharing_notice) return payload.sharing_notice;
  }
  return null;
}
