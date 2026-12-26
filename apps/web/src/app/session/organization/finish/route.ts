import { handleSession } from "@/lib/server/auth";
import { defaultUpstream } from "@/lib/server/upstream";

export const dynamic = "force-dynamic";

export function POST(request: Request): Promise<Response> {
  return handleSession("organization-finish", request, defaultUpstream());
}
