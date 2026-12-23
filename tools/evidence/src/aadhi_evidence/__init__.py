"""Acceptance evidence: what the tests of one build prove, linked to the requirement tracker.

The rule this package enforces (execution plan rule 10, Version 3.0 sections 18 and 33.2):
a requirement or acceptance group is only ever reported at the level a passing automated
test supports. Nothing here can mark anything PASS; that needs an independent reviewer's
recorded sign-off as well.

    tracker.py   the requirement tracker export and the acceptance scenarios
    plugin.py    pytest plugin: checks links while collecting, records one result per test
    junit.py     results of the web and mobile test runners (JUnit XML with tagged names)
    records.py   one evidence record per test, with its hash
    status.py    the level each requirement, scenario and group has reached
    report.py    the evidence bundle and the reports made from it
    cli.py       `python -m aadhi_evidence report|check|sync`
"""
