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
