# Acceptance tests

One folder per acceptance group, AT-01 to AT-32 (Version 3.0 sections 18 and 33.2).

| In each folder | |
|---|---|
| `README.md` | What the group must prove and what a pass still needs from outside |
| `scenarios.yaml` | The separate scenarios, each `automated` or `external`, due in the `beta` or `later` |
| `test_*.py` | Acceptance tests, each naming the scenario and requirements it proves |

## Writing one

1. Find the scenario in the group's `scenarios.yaml`. If the behaviour you built is not
   listed, add a scenario at the end; never renumber or reuse an ID.
2. Write the test against the real service: its application from `service_app` or
   `service_client` (see `conftest.py`), a real database where the behaviour needs one, and
   the paper venue. A test against a mock of the thing being proven is not evidence.
3. Mark it and say in the docstring what is expected:

   ```python
   @pytest.mark.scenario("AT-06.01")
   @pytest.mark.req("V3-11.03")
   def test_concurrent_reservations_never_overspend(...):
       """Two hundred concurrent reservations against one budget never reserve more than it holds."""
   ```

4. If the scenario, alone or with others, covers a whole requirement, add the requirement
   to the scenario's `closes` list. A requirement becomes TESTED only when every scenario
   that lists it is proven by a test that names it; until then it is IN TEST.
5. `make acceptance`, then `make evidence` to see what the build now proves.

The run stops if a test here names no scenario or requirement, names an unknown ID or
another group's scenario, names a scenario that needs outside evidence, or is skipped or
expected to fail. Financial and risk invariants get property tests.

A group reaches TESTED when every automated scenario has a passing test. PASS also needs
the outside evidence in its README and an independent reviewer; no test run sets it.

## All the services together

The `platform` fixture (`_platform.py`) starts every merged service as its real application
on one real PostgreSQL, with real sign-in, service tokens and event delivery. Only the
network, the clock of the market and the simulated price feed are under the test's control.

| Fixture | What it gives |
|---|---|
| `platform` | The running services. `call` and `ask` send a contract operation by its ID, `deliver` runs the workers and relays once, `advance` moves the market's clock, `down` cuts a service off |
| `organisation` | A workspace with an administrator, a risk officer and a portfolio manager with a funded paper account and limits |
| `busy` | A workspace that has used every implemented operation once, with the requests kept in `sent` |

## The web app in a browser

The `site` fixture (`_browser.py`) builds the web app as its container image does, serves it
against the services of `platform` and opens it in Chrome. `site.signed_in(person, path)`
signs somebody in through the form and gives a Playwright page; `site.complaints` holds every
script error and every script the content policy blocked, and should end empty. While it runs, the relays, the
order worker and the price alerts run by themselves, as on the server. It needs `pnpm install`
and Chrome or Chromium (`AADHI_CHROME` names one that is not on the path).

## The load test

`tools/load/load_test.py` measures a running platform from outside (ADR 0043).
`test_load_program.py` here only shows that the program works, small and short. It claims no
scenario: AT-10.01 needs the run on the beta server.

## The phone app beside it

The `phone` fixture (`_phone.py`) starts the real Flutter app on a screen of a phone's size,
against the services of `platform`. `phone.sign_in(person)`, `section`, `tap`, `enter` and
`reach` act as a person would, and each returns the texts then on the screen. Only the phone's
own parts are stand-ins: key store, fingerprint reader, file picker and share sheet. A fault the
app reports fails the test. It needs Flutter (`AADHI_FLUTTER` names one that is not on the path),
the Dart client (`make contracts`) and `make -C apps/mobile brand`. Without Flutter these tests
are left out on your machine; the pipeline always runs them.

The scan for known vulnerabilities (AT-09.06) needs OSV-Scanner in the same way:
`AADHI_OSV_SCANNER` names one that is not on the path. `make vulnerabilities` shows what it finds.

`emulated_phone` is the same for a scenario that names an emulator (AT-02.10 to .18). The job
"Phone journeys on an emulator" installs the app there and sets `AADHI_PHONE_DEVICE` to its adb
name; the other jobs leave these tests out. On your machine they run without an emulator unless
you name one, which is good for writing them, but only the pipeline's run is the evidence.

`installed_phone` is the app on one phone that a test opens, kills (`opened`) and upgrades
(`install`). What the app stored stays there, on an emulator in the phone's own key store. Its
connection is `phone_line`, which a test can `cut` and `restore`, or let lose its answers. A test
that looks into the phone itself also asks for `on_a_device`, and runs only where there is one.

## One file per service and area

Nothing here is a shared list, so work on two services does not meet in one file:

| Folder | One file per | Add one when |
|---|---|---|
| `services/` | service, saying how its application is started | A service is new |
| `walks/` | area, using its operations once and naming their rules | An area is new; an operation of an area that exists goes into its file |

**When a service gains an operation, use it in a walk.** The role, tenant, account, mode and
token tests repeat every request made there as somebody who must be refused, and they fail
while an implemented operation is missing. An operation that is open to every role is named
in `everyone` of its walk, so that opening one is a decision.
