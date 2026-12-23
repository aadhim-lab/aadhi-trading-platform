# apps/web

Owner: WP-17.

Next.js web app (React, TypeScript). Uses `@aadhi/contracts` for every API call and `@aadhi/sdk` for money. Reads name, logo and colours from `packages/brand`.

Foundation only: this folder is reserved so ownership is settled. WP-17 creates the app here.

Rules that apply from the first screen:

- No business logic for money, risk or orders in the client. The server decides.
- Every screen that shows trading results shows them as simulated.
- Bots run on the server. Closing the app stops nothing.
- No broker credentials ever reach the device or the browser.
