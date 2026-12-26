# apps/web

Owner: WP-17.

The web app: Next.js, React and TypeScript. It is the full workstation on a desktop and
lays itself out again for tablets and phones. It calls the API only through the generated
client in `@aadhi/contracts`, uses `@aadhi/sdk` for money, and takes its name, logo and
colours from `packages/brand`.

## Run it

```
make bootstrap                      # once, from the repository root
cp apps/web/.env.example apps/web/.env.local
pnpm --filter @aadhi/web dev        # http://localhost:3000
```

To look at the screens without the backend, start the stand-in API first. It is typed
against the contract and is used by the tests; it is never part of the built app.

```
node apps/web/tests/support/serve-fake-api.ts     # prints the sign-in details
AADHI_API_URL=http://127.0.0.1:8099/api pnpm --filter @aadhi/web dev
```

Checks: `pnpm --filter @aadhi/web typecheck`, `lint`, `test` and `build`.

## How it is put together

| Part | Where | What it does |
|---|---|---|
| Brand | `scripts/brand.mjs`, `src/lib/brand.ts` | Writes colour variables and copies logos from `packages/brand` before every run. Nothing is committed. |
| Design tokens | `src/app/globals.css` | Every colour is derived from the brand variables, for light and dark. No colour value appears anywhere else; a test checks this. |
| Components | `src/components/ui` | Buttons, fields, dialog, badges, cards, tables that become cards on a phone, money and freshness display, loading, empty and error states. |
| Shell | `src/components/shell` | Side bar on a desktop, tab bar on a phone, account switcher, simulated banner, halt banner, emergency stop. `nav.ts` is the one list of sections. |
| Screens | `src/features`, `src/app` | One file per screen. Pages in `src/app` only mount them. |
| Words | `src/lib/copy.ts` | Labels shared with the Android and iPhone apps. |
| User guide | `scripts/guide.mjs`, `src/lib/guide.ts` | Shows `docs/user-guide.md`, the one text for the web, the phones and GitHub. Change it there. |
| Session | `src/lib/server`, `src/app/session`, `src/app/api` | See below. |

## Session and security

- The browser never holds a token. `/session/*` performs sign-in against the API on the
  server and keeps the access and refresh tokens in `httpOnly`, `Secure`,
  `SameSite=Strict`, host-only cookies.
- The browser reaches the API only through `/api/v1/*` on its own origin. That route adds
  the bearer token, refuses internal and token-returning routes, refuses changes that come
  from another site, renews an expired access token once (one renewal shared by calls made
  at the same time, because refresh tokens are single use) and caches nothing.
- `src/proxy.ts` sets a strict content security policy with a nonce per request. Inline
  styles are blocked, so components use classes; lint refuses a `style` prop.
- Every change carries an idempotency key that stays the same when the same change is
  repeated, so a double press or a retry after a lost connection cannot act twice. Changes
  are never retried automatically.

The token renewal is shared inside one web server process, which is how the beta runs.
Running more than one needs a shared lock first (`src/lib/server/refresh.ts`).

## Rules that apply to every screen

- No business logic for money, risk or orders in the client. The server decides; the
  screen shows what the server said.
- Money, prices and quantities are decimal strings end to end. Never `number`.
- Every screen that shows trading results shows them as simulated.
- Profit and loss carry a printed sign and a spoken word, never colour alone.
- A figure is shown with the time it was true, and a failed panel shows an error, not an
  old number.
- Bots run on the server. Closing the app stops nothing.
- The guided start asks for one confirmation and then runs by itself (ADR 0051). The page
  sends only the person's own steps; the services decide every day after that.
- The emergency stop is on every signed-in screen and is never hidden behind a plan.
- A section appears in the navigation when its screen works against the real service.
