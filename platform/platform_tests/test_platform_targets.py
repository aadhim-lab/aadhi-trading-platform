"""How the monthly targets of version 3.0 are worked out (platform/monitoring/targets.yml)."""

from __future__ import annotations

import re
import subprocess

import pytest
import yaml

from .conftest import PLATFORM, tool

pytestmark = pytest.mark.at("AT-10")

MONITORING = PLATFORM / "monitoring"


@pytest.mark.req("V3-17.03", "V3-17.04", "V3-17.08")
def test_the_rules_count_what_the_targets_say() -> None:
    """Prometheus' own test tool runs the cases of targets_test.yml: a service that is down, one
    whose measurement is missing, failed and unauthorized requests, orders without an answer,
    and prices that reach the screen late."""
    done = subprocess.run(
        [tool("promtool"), "test", "rules", str(MONITORING / "targets_test.yml")],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.req("V3-17.03", "V3-17.04")
def test_what_is_kept_covers_the_month_that_is_measured() -> None:
    compose = yaml.safe_load((PLATFORM / "compose" / "docker-compose.server.yml").read_text())
    command = compose["services"]["prometheus"]["command"]
    kept = next(re.search(r"retention\.time=(\d+)d", c) for c in command if "retention" in c)
    assert kept is not None and int(kept.group(1)) > 30
    # A new release brings new rules to a Prometheus that keeps running.
    assert "--config.auto-reload" in command
    assert "../monitoring:/etc/aadhi/monitoring:ro" in compose["services"]["prometheus"]["volumes"]
    # The rules count in steps of 15 seconds, so they and the probes must run that often.
    rules = yaml.safe_load((MONITORING / "targets.yml").read_text())["groups"]
    assert next(g for g in rules if g["name"] == "usable")["interval"] == "15s"
    scraping = yaml.safe_load((MONITORING / "prometheus.yml").read_text())
    assert scraping["global"]["scrape_interval"] == "15s"
