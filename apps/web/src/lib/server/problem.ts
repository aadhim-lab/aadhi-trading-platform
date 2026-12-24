import type { Problem } from "@aadhi/contracts";

/** A problem document in the API's own format, for errors raised by the web server itself. */
export function problemResponse(
  status: number,
  code: Problem["code"],
  title: string,
  detail: string,
  requestId: string,
  reasonCodes?: string[],
): Response {
  const body: Problem = {
    type: "about:blank",
    title,
    status,
    code,
    detail,
    trace_id: requestId.replaceAll("-", ""),
    request_id: requestId,
    ...(reasonCodes ? { reason_codes: reasonCodes } : {}),
  };
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/problem+json",
      "Cache-Control": "no-store",
      "X-Request-Id": requestId,
    },
  });
}
