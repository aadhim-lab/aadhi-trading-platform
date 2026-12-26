# apps/mobile

Owner: WP-18.

Flutter app for Android and iPhone, one codebase. It uses the generated Dart client in
`packages/contracts/dist/dart` for every call and the exact-money package in
`packages/sdk/dart`. Name, logo, colours, domain and the legal notice come from
`packages/brand`.

## Run it

```
make contracts                 # at the repository root: generates the API client
make -C apps/mobile check      # brand, format check, analysis, tests
make -C apps/mobile run API_BASE_URL=http://10.0.2.2:8080/api   # debug build, local backend
```

Flutter 3.50 or later. `make -C apps/mobile help` lists the other targets.

## What is here

| Path | What |
|---|---|
| `lib/src/brand/` | Reads `brand.json`; builds the light and dark themes from it |
| `lib/src/api/backend.dart` | The one way to the backend: generated client, bearer token, contract errors |
| `lib/src/api/live_feed.dart` | The live connection: hints of what to read again. Without it the screens ask on their own |
| `lib/src/session/` | Sign-in steps, session renewal, Keystore and Keychain storage, app lock with biometrics |
| `lib/src/screens/` | Sign-in, lock, and the signed-in workspace: Home, Markets, Trade, Portfolio and More (Accounts, Risk, Strategies, Bots, Opportunities, Costs, Assistant, Reports, People, Audit, Usage, What may be traded, Settings), order entry, the decision record behind an order and checking it again, writing strategies and testing them on past prices, making and steering bots, the guided start from two answers to a plan that runs by itself or to one bot, opportunities, costs, reports, people and the audit list, importing trades, splits and dividends of an instrument, the alerts behind the bell, the person's own lists and price alerts, the assistant's statements with their records, notes on an account or an order, rebalancing proposals, a finished order against the ledger's books, and the emergency stop |
| `lib/src/orders/` | Placing one order: review, confirm, and finding out what happened when no answer came |
| `lib/src/risk/` | Who may do what (to avoid offering what the risk service would refuse) and the limit fields |
| `lib/src/reports/` | Handing a finished report file to the phone's share panel |
| `lib/src/strategies/` | The editable values of a strategy's rules, and the steps from a confirmed guided start to its running bot or its autopilot |
| `lib/src/imports/` | Choosing a tradebook file and sending it to be read, then confirmed |
| `lib/src/guide.dart` | Reads `docs/user-guide.md`, the one text for the web, the phones and GitHub. Change it there |
| `lib/src/strings.dart` | Every word the app shows, shared with the web app's wording |
| `tool/sync_brand.dart` | Copies the brand into the app and makes the launcher icons |
| `test/` | Tests; names carry the requirement or rule they prove |

## Rules that apply to every screen

- No business logic for money, risk or orders in the client. The server decides.
- Every screen that shows trading results shows them as simulated. The strip under the
  app bar is on every signed-in screen; an item that carries results also gets the badge.
- Money, prices and quantities are `aadhi_sdk` decimals built from the contract's strings.
  Never `double`, except to find a point's place in a chart.
- Bots run on the server. Closing the app stops nothing, and the app queues no orders offline.
- No broker credentials ever reach the device. The only secret on the phone is the session
  token, held in the Android Keystore or the iPhone Keychain and erased on sign-out.
- The user, tenant, roles and what is switched on come from `GET /v1/me`. The app does not
  read them out of the token.
- Anything opened from the workspace uses the workspace's own navigator, so the app lock and
  the app-switcher cover are always on top of it.
- A change is sent with an idempotency key that is kept until it succeeds, so trying again
  after a lost answer does not repeat it.
- An order whose answer was lost is never sent as a new order. The app looks it up first, and
  sending it again carries the same client order ID, which is also the idempotency key. An
  unanswered order outlives the app lock and blocks new orders on that account until it is
  settled.
- An order can be placed only from a review less than 30 seconds old that risk would accept.
- The emergency stop is in the app bar of every signed-in screen, for every role. A stop is
  shown as done only when the risk service has said so.
- The Evidence Card of a strategy version shows one result: the newest final check with figures,
  or else the newest test on unseen prices, or else the newest test. Never the best looking one,
  and never the result of another version. It is on the strategy and where a bot is set up.
- A signed copy of a decision record is handed on byte for byte, and sent to be checked as it was
  received, because its signatures cover the exact text.
- The guided start sends its limits on exactly as the server set them and shows every strategy that
  was tested. The steps after the one confirmation can be repeated: each reads whether it was done.
- The autopilot is offered only with its rules in words and the risk limits on the screen. It is on
  before its first bot is made, a refusal takes the unused permission back, and what it says about
  the present is the server's text. An answer older than the last step never replaces it.
- A strategy version is reviewed on its own words, its saved rules and its evidence, and the
  decision names the hash of what was shown. A person's review of their own version is never
  shown as an independent one. A bot whose version nobody approved says so where it is started.
- Which screens are opened is counted only while the person allows it in Settings, where the
  server's notice is shown. Only a name from the contract's closed list is sent. A count that does
  not arrive is dropped, never kept for later or shown as a problem.
- An invited person reads the server's notice and agrees to it before the account is made. The text
  is never kept in the app, and without it nobody goes on.
- The server's "not for sharing" line stays with every portfolio, report and cost figure it covers.
- A section is added to the navigation bar only when it shows real answers from the server.

## Brand and store identifiers

Nothing brand-related is committed here. `make brand` copies `brand.json` and the logos into
`assets/brand/`, resizes the app icon for both platforms and writes the iPhone display name.
Android reads its label and identifier from `brand.json` in `android/app/build.gradle.kts`.

Until the owner confirms the final name, `app_identifiers` in `brand.json` is empty and both
platforms build with a `com.example` placeholder, which Google Play and the App Store refuse.
An interim build therefore cannot be published by accident. When the name is final: set the
identifiers in `brand.json`, set `PRODUCT_BUNDLE_IDENTIFIER` in the Xcode project, and supply
signing outside the repository (`android/key.properties` for Android, which is ignored by git).

## Installing on an Android phone without a store

Actions, "Android build to install", Run workflow on main, builds the release app for the brand's
own server address, leaves the file in a draft release, which the public cannot see, and checks on
an emulator that the app starts and reaches the server. The file is unsigned, because this
repository is public and holds no key. Whoever hands it to testers signs it outside the repository, always with the same
test key, or phones refuse it as an update, and then deletes the draft. The test key is not the
later store key, and the placeholder identifier means that the store app installs beside this one.

## Not done yet

- Opening an invitation link straight into the app, which needs the final app identifiers. For
  now the link opens the web app, or is pasted into the app.
- Signed store builds, which wait for the Google and Apple developer accounts.
