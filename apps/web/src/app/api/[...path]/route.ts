import { proxyApi } from "@/lib/server/api-proxy";
import { defaultUpstream } from "@/lib/server/upstream";

export const dynamic = "force-dynamic";

type Context = { params: Promise<{ path: string[] }> };

async function handle(request: Request, context: Context): Promise<Response> {
  const { path } = await context.params;
  return proxyApi(request, path, defaultUpstream());
}

export { handle as DELETE, handle as GET, handle as HEAD, handle as PATCH, handle as POST, handle as PUT };
