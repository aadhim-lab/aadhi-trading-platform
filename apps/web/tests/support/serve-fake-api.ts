/**
 * Runs the stand-in API on a port, to look at the screens without the backend:
 *
 *   node tests/support/serve-fake-api.ts          # listens on 8099
 *   AADHI_API_URL=http://127.0.0.1:8099/api pnpm dev
 *
 * Sign in with the email, password and code printed at start.
 */
import { createServer } from "node:http";
import { CREDENTIALS, createFakeApi } from "./fake-api.ts";

const port = Number(process.env.PORT ?? "8099");
const api = createFakeApi({ requireAuth: true });
if (process.env.FAKE_ENROL === "1") api.state.mfaEnrolled = false;

createServer(async (incoming, outgoing) => {
  const chunks: Buffer[] = [];
  for await (const chunk of incoming) chunks.push(chunk as Buffer);
  const headers = new Headers();
  for (const [name, value] of Object.entries(incoming.headers)) {
    if (typeof value === "string") headers.set(name, value);
  }
  const hasBody = incoming.method !== "GET" && incoming.method !== "HEAD" && chunks.length > 0;
  const response = await api.handle(
    new Request(`http://127.0.0.1:${port}${incoming.url ?? "/"}`, {
      method: incoming.method ?? "GET",
      headers,
      ...(hasBody ? { body: Buffer.concat(chunks) } : {}),
    }),
  );
  outgoing.writeHead(response.status, Object.fromEntries(response.headers));
  outgoing.end(Buffer.from(await response.arrayBuffer()));
}).listen(port, "127.0.0.1", () => {
  console.log(`Stand-in API on http://127.0.0.1:${port}/api`);
  console.log(`Sign in as ${CREDENTIALS.email} / ${CREDENTIALS.password} / code ${CREDENTIALS.code}`);
});
