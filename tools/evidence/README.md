# Acceptance evidence tool

Links test results to the requirement tracker and reports what one build proves. Owned by
WP-19. The rules are in `docs/adr/0011-acceptance-evidence.md`.

```
make acceptance     # acceptance tests only
make evidence       # every Python test, then the report in .evidence/
make tracker-sync   # set docs/tracker status and evidence columns from the tests
```

`make evidence` writes:

| File | Contents |
|---|---|
| `.evidence/evidence.md` | Summary for people: groups, scenarios and requirements with evidence |
| `.evidence/evidence.json` | Every test record and status, with one hash over the bundle |
| `.evidence/requirements.csv`, `acceptance-tests.csv` | The tracker export with status and evidence filled in, for the tracker sheet |

`uv run python -m aadhi_evidence verify .evidence/evidence.json` checks that a bundle was
not altered after it was written.

## Linking a test

```python
@pytest.mark.req("V3-11.03")  # any test, anywhere
@pytest.mark.at("AT-06")
@pytest.mark.scenario("AT-06.01")  # acceptance tests, in tests/acceptance/AT-06/ only
@pytest.mark.req("V3-11.03")
def test_concurrent_reservations_never_overspend():
    """One sentence saying what is expected. It becomes the record's expected result."""
```

Web and mobile tests put the IDs in the test name, or in the name of the `describe` block
around it, in square or round brackets, and their JUnit results are added with
`--junit`:

```ts
test("[AT-02.03] [V3-01.02] a paper order placed on the web is marked simulated", ...)
```

```
uv run python -m aadhi_evidence report --strict --junit web=apps/web/test-results/junit.xml
```

## Modules

| Module | Purpose |
|---|---|
| `tracker.py` | Reads the tracker export, the scenario lists and the sign-offs |
| `plugin.py` | pytest plugin: checks links at collection, records one result per test |
| `junit.py` | Reads results of the web and mobile runners |
| `records.py` | The evidence record and its hash |
| `status.py` | Levels, false-claim and sign-off rules |
| `report.py` | Bundle, reports and tracker sync |
