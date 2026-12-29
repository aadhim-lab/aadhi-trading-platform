"""The server stack, monitoring and scripts, checked as files.

These are the rules a reviewer would check by eye on every change: nothing but the edge is
reachable, every container is locked down and gets only its own secrets, everything that
runs is watched, and every alert tells the owner what to do.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from .conftest import PLATFORM, REPO

pytestmark = [pytest.mark.req("V3-05.07", "V3-15.01"), pytest.mark.at("AT-09", "AT-10")]

STACK: dict[str, Any] = yaml.safe_load(
    (PLATFORM / "compose" / "docker-compose.server.yml").read_text()
)
CONTAINERS: dict[str, dict[str, Any]] = STACK["services"]
SERVICES = sorted(p.name for p in (REPO / "services").iterdir() if (p / "pyproject.toml").is_file())
OURS = [*SERVICES, "web", "edge"]
SCRIPTS = sorted([*(PLATFORM / "server").glob("*.sh"), *(PLATFORM / "backup").glob("*.sh")])


def networks(name: str) -> set[str]:
    declared = CONTAINERS[name].get("networks", [])
    return set(declared)


def secrets_of(name: str) -> set[str]:
    return {s["source"] if isinstance(s, dict) else s for s in CONTAINERS[name].get("secrets", [])}


def test_every_service_of_the_repository_runs_in_the_stack() -> None:
    assert set(OURS) <= set(CONTAINERS)
    library = (PLATFORM / "server" / "lib.sh").read_text()
    listed = re.search(r'^AADHI_SERVICES="([^"]+)"', library, re.M)
    assert listed and listed.group(1).split() == SERVICES


@pytest.mark.req("V3-05.02")
def test_only_the_edge_is_reachable_from_outside() -> None:
    published = {name: c["ports"] for name, c in CONTAINERS.items() if c.get("ports")}
    assert set(published) == {"edge", "prometheus"}
    assert sorted(published["edge"]) == ["443:443", "443:443/udp", "80:80"]
    assert all(str(p).startswith("127.0.0.1:") for p in published["prometheus"])
    assert STACK["networks"]["backend"] == {"internal": True}
    assert STACK["networks"]["monitoring"] == {"internal": True}
    assert not any(c.get("network_mode") for c in CONTAINERS.values())
    # Only what must fetch or send something has a route out.
    with_route_out = {n for n in CONTAINERS if networks(n) & {"public", "egress"}}
    assert with_route_out == {"edge", "data", "alertmanager", "blackbox", "sign-in-relay"}
    for name in ["postgres", "redis", "redpanda", "risk", "oms", "ledger", "passport", "control"]:
        assert networks(name) == {"backend"}, name


@pytest.mark.req("V3-05.02")
def test_the_way_out_to_identity_providers_is_closed_and_holds_nothing() -> None:
    relay = CONTAINERS["sign-in-relay"]
    assert relay["environment"] == {
        "AADHI_SIGN_IN_HOSTS": "${AADHI_SIGN_IN_HOSTS:-}",
        "AADHI_SMTP_HOST": "${AADHI_SMTP_HOST:-}",
    }
    assert secrets_of("sign-in-relay") == set() and "volumes" not in relay
    assert relay["read_only"] is True and relay["cap_drop"] == ["ALL"]


def test_images_are_addressed_by_commit_or_pinned_version() -> None:
    for name, container in CONTAINERS.items():
        image = container["image"]
        if name == "sign-in-relay":  # another program of the same image
            assert image == CONTAINERS["control"]["image"]
        elif name in OURS:
            assert image == f"${{AADHI_REGISTRY:?}}/{name}:${{AADHI_RELEASE:?}}", name
        else:
            assert re.search(r":v?\d+\.\d+\.\d+", image), f"{name}: pin {image} to a version"
        assert not image.endswith(":latest")


def test_every_container_is_locked_down() -> None:
    for name, container in CONTAINERS.items():
        assert "no-new-privileges:true" in container.get("security_opt", []), name
        assert not container.get("privileged"), name
        assert container.get("restart") == "unless-stopped", name
        assert container.get("mem_limit"), name
        assert "/var/run/docker.sock" not in json.dumps(container), name
    for name in [
        *OURS,
        "redis",
        "prometheus",
        "alertmanager",
        "blackbox",
        "node-exporter",
        "postgres-exporter",
    ]:
        container = CONTAINERS[name]
        assert container.get("read_only") is True, name
        assert container.get("cap_drop") == ["ALL"], name
    assert CONTAINERS["edge"].get("cap_add") == ["NET_BIND_SERVICE"]
    assert not any(c.get("cap_add") for n, c in CONTAINERS.items() if n != "edge")


def test_each_container_gets_only_its_own_secrets() -> None:
    for service in SERVICES:
        expected = {f"database_url_{service}", f"service_secret_{service}"}
        if service == "control":
            expected |= {"control_signing_key", "control_data_key", "control_service_secret_hashes", "smtp_password"}  # fmt: skip
        if service == "risk":
            expected.add("risk_signing_key")
        if service == "passport":
            expected.add("passport_keys")
        assert secrets_of(service) == expected, service
    assert secrets_of("edge") == set() and secrets_of("web") == set()
    assert secrets_of("postgres") == {"postgres_admin_password"}
    used = set().union(*(secrets_of(n) for n in CONTAINERS))
    assert used == set(STACK["secrets"])
    for name, secret in STACK["secrets"].items():
        assert secret == {"file": f"${{AADHI_SECRETS_DIR:-/etc/aadhi/secrets}}/{name}"}
    # No secret value is written into the stack file or passed as a plain variable.
    for name, container in CONTAINERS.items():
        for key, value in (container.get("environment") or {}).items():
            if re.search(r"PASSWORD|SECRET|KEY|TOKEN|DATABASE_URL", key) and not key.endswith(
                "_FILE"
            ):
                pytest.fail(f"{name}: {key}={value} must come from a secret file")


def test_secrets_setup_makes_every_secret_the_stack_mounts() -> None:
    script = (PLATFORM / "server" / "init-secrets.sh").read_text()
    for name in STACK["secrets"]:
        generic = re.sub("_(" + "|".join(SERVICES) + ")$", "_$service", name)
        assert name in script or generic in script, f"init-secrets.sh does not make {name}"


@pytest.mark.req("V3-19.01")
def test_nothing_in_the_stack_can_turn_live_trading_on() -> None:
    text = (PLATFORM / "compose" / "docker-compose.server.yml").read_text()
    for script in SCRIPTS:
        text += script.read_text()
    assert not re.search(r"LIVE_TRADING|AADHI_LIVE|BROKER_|EXCHANGE_API", text)
    for service in SERVICES:
        assert CONTAINERS[service]["environment"]["AADHI_ENV"] == "production"


@pytest.mark.req("V3-05.12")
def test_no_address_is_hard_coded_and_the_domain_comes_from_the_brand_file() -> None:
    domain = json.loads((REPO / "packages/brand/brand.json").read_text())["domain"]
    for path in PLATFORM.rglob("*"):
        if path.is_file() and path.suffix in {
            ".yml",
            ".yaml",
            ".sh",
            ".Dockerfile",
            ".service",
            ".timer",
        }:
            text = path.read_text()
            assert domain not in text, path
            assert not re.search(
                r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",
                text.replace("127.0.0.1", "").replace("0.0.0.0", ""),
            ), path
    assert "brand.json" in (PLATFORM / "server" / "lib.sh").read_text()
    edge = CONTAINERS["edge"]["environment"]
    assert edge["AADHI_SITE_ADDRESS"] == "${AADHI_DOMAIN:?}"
    assert edge["AADHI_API_ADDRESS"] == "api.${AADHI_DOMAIN:?}"


def test_everything_that_runs_is_watched() -> None:
    prometheus = yaml.safe_load((PLATFORM / "monitoring" / "prometheus.yml").read_text())
    jobs = {job["job_name"]: job for job in prometheus["scrape_configs"]}
    probed = {
        re.match(r"http://([^:/]+)", target).group(1)  # type: ignore[union-attr]
        for target in jobs["service-ready"]["static_configs"][0]["targets"]
    }
    assert probed == set(SERVICES)
    for target in jobs["service-ready"]["static_configs"][0]["targets"]:
        assert target.endswith(":8000/readyz")
    assert set(jobs["service-counts"]["static_configs"][0]["targets"]) == {
        f"{service}:8000" for service in SERVICES
    }
    reached = set()
    for job in jobs.values():
        for config in job.get("static_configs", []):
            for target in config["targets"]:
                reached.add(re.sub(r"^https?://", "", target).split(":")[0].split("/")[0])
    reached.discard("localhost")
    known = set(CONTAINERS) | {"gateway"}
    assert reached <= known, f"monitoring names containers that do not exist: {reached - known}"
    assert {"web", "gateway", "node-exporter", "postgres-exporter"} <= reached


def test_every_alert_says_what_it_means_and_what_to_do() -> None:
    rules = yaml.safe_load((PLATFORM / "monitoring" / "alerts.yml").read_text())
    runbook = (REPO / "docs" / "runbooks" / "alerts.md").read_text()
    anchors = {
        re.sub(r"[^a-z0-9-]", "", h.lower().replace(" ", "-"))
        for h in re.findall(r"^## (.+)$", runbook, re.M)
    }
    names = []
    for group in rules["groups"]:
        for rule in group["rules"]:
            names.append(rule["alert"])
            assert rule["labels"]["severity"] in {"critical", "warning"}
            assert rule["annotations"]["summary"]
            file, _, anchor = rule["annotations"]["runbook"].partition("#")
            assert file == "docs/runbooks/alerts.md" and anchor in anchors, rule["alert"]
    assert len(names) == len(set(names))
    assert {
        "ServiceNotReady",
        "DatabaseDown",
        "BackupTooOld",
        "RestoreTestTooOld",
        "ChangeLogNotShipped",
        "RecoveryTestTooOld",
        "MonitorsNotRunning",
        "CertificateExpiresSoon",
        "DiskAlmostFull",
    } <= set(names)
    # The timestamps the backup alerts read are the ones the scripts write.
    scripts = "".join(
        p.read_text()
        for folder in ("backup", "monitoring", "server")
        for p in (PLATFORM / folder).iterdir()
        if p.suffix in {".sh", ".sql"}
    )
    # A service counts these itself; the library adds the ending to a counter's name.
    counted = (REPO / "packages/sdk/python/src/aadhi_sdk/service.py").read_text() + (
        REPO / "services/data/src/aadhi_data/price_lag.py"
    ).read_text()
    for metric in re.findall(r"\baadhi_[a-z_]+", json.dumps(rules)):
        assert metric in scripts or f'"{metric.removesuffix("_total")}"' in counted, metric


@pytest.mark.req("V3-17.10")
@pytest.mark.at("AT-10")
def test_the_database_hands_over_its_log_often_enough_for_the_recovery_target() -> None:
    """At most 5 minutes of data may be lost: up to a minute until a piece is closed, up to
    a minute until the timer runs, and an alarm when nothing was shipped for 5 minutes."""
    command = CONTAINERS["postgres"]["command"]
    assert "archive_mode=on" in command and "archive_timeout=60" in command
    assert any(str(v).endswith("/wal:/wal") for v in CONTAINERS["postgres"]["volumes"])
    backup = PLATFORM / "backup"
    assert "OnCalendar=minutely" in (backup / "aadhi-log.timer").read_text()
    alarm = next(
        rule
        for group in yaml.safe_load((PLATFORM / "monitoring" / "alerts.yml").read_text())["groups"]
        for rule in group["rules"]
        if rule["alert"] == "ChangeLogNotShipped"
    )
    assert "> 300" in alarm["expr"] and alarm["labels"]["severity"] == "critical"
    # Every timer is installed, switched on, and runs a script that exists.
    bootstrap = (PLATFORM / "server" / "bootstrap.sh").read_text()
    enabled = next(
        line for line in bootstrap.splitlines() if line.startswith("systemctl enable --now aadhi-")
    )
    for timer in backup.glob("*.timer"):
        assert timer.name in enabled and bootstrap.count(timer.name) == 2, timer.name
        service = timer.with_suffix(".service")
        assert f"backup/{service.name}" in bootstrap
        for script in re.findall(r"^ExecStart=/opt/aadhi/repo/(\S+)", service.read_text(), re.M):
            assert (REPO / script).stat().st_mode & 0o111, script


def test_every_event_routed_to_the_control_service_is_one_it_takes() -> None:
    from aadhi_contracts import topics
    from aadhi_control.alerts import SOURCES

    routes = json.loads(CONTAINERS["control"]["environment"]["AADHI_EVENT_ROUTES"])
    routed = {topic for topic, urls in routes.items() if any("//control:" in u for u in urls)}
    assert routed == set(SOURCES)
    assert {topic: topics.TOPICS[topic].owner for topic in routed} == SOURCES


# Settings a service reads that the stack leaves out on purpose, and why that is right.
LEFT_OUT = {
    "AADHI_AI_PROVIDER": "no outside model until the owner provides a key and a budget (ADR 0034)",
    "AADHI_AI_API_KEY": "as above; it is a secret file when it exists",
    "AADHI_AI_MONTHLY_BUDGET_USD": "as above; there is no default budget",
    "AADHI_AI_INPUT_PRICE_PER_MTOK_USD": "as above; prices are the provider's, never assumed",
    "AADHI_AI_OUTPUT_PRICE_PER_MTOK_USD": "as above",
    "AADHI_AI_MODEL": "the default model is the intended one",
    "AADHI_AI_TENANT_MONTHLY_TOKENS": "the default monthly limit of a workspace is intended",
    "AADHI_AI_RUNS_PER_MINUTE": "the default limit per person is intended",
    "AADHI_AUTH_ISSUER": "the default is the same in every service",
    "AADHI_CONTROL_RETIRED_KEYS": "only while a signing key is being rotated (runbook)",
    "AADHI_DATA_NEWS_ENABLED": "off until the owner switches headlines on (decision record 0031)",
    "AADHI_DATA_SYNTHETIC_SEED": "the default market is the intended one",
    "AADHI_LEDGER_COST_BASIS": "FIFO is the intended default",
    "AADHI_LEDGER_DATABASE_URL": "older name; AADHI_DATABASE_URL is set",
    "AADHI_SIGN_IN_HOSTS": "read by the relay beside the control service, which has it",
    "AADHI_TCA_DATABASE_URL": "older name; AADHI_DATABASE_URL is set",
}


def test_every_setting_a_service_reads_is_set_or_left_out_on_purpose() -> None:
    """A service with a missing address starts and then refuses everything, so a setting
    nobody put in the stack is found here and not on the server."""
    recipe = (PLATFORM / "docker" / "service.Dockerfile").read_text()
    in_image = set(re.findall(r"\b(AADHI_[A-Z0-9_]+)=", recipe))
    for service in SERVICES:
        given = set(CONTAINERS[service]["environment"]) | in_image
        given |= {name.removesuffix("_FILE") for name in given}
        read = set()
        for file in (REPO / "services" / service / "src").rglob("*.py"):
            read |= set(re.findall(r"""["'](AADHI_[A-Z0-9_]+)["']""", file.read_text()))
        assert read - given <= set(LEFT_OUT), f"{service} reads settings the stack does not set"


def test_scripts_parse_stop_on_errors_and_are_executable() -> None:
    assert len(SCRIPTS) >= 9
    for script in SCRIPTS:
        subprocess.run(["bash", "-n", str(script)], check=True)
        if script.name == "lib.sh":
            continue
        text = script.read_text()
        assert text.startswith("#!/usr/bin/env bash\n"), script
        assert "set -euo pipefail" in text, script
        assert script.stat().st_mode & 0o111, f"{script} is not executable"


@pytest.mark.req("V3-05.12")
def test_server_preparation_refuses_a_machine_that_already_hosts_something() -> None:
    script = (PLATFORM / "server" / "bootstrap.sh").read_text()
    check = script.index("Checking that this server is empty")
    assert check < script.index("apt-get"), "the empty-server check must come before any change"
    assert "--new-server" in script and "nothing was changed" in script
    result = subprocess.run(
        ["bash", str(PLATFORM / "server" / "bootstrap.sh")], capture_output=True, text=True
    )
    assert result.returncode != 0 and "usage" in result.stderr


@pytest.mark.req("V3-16.03")
def test_a_deployment_takes_a_commit_on_main_backs_up_first_and_checks_readiness() -> None:
    script = (PLATFORM / "server" / "deploy.sh").read_text()
    assert "merge-base --is-ancestor" in script and "origin/main" in script
    order = [
        script.index(step)
        for step in [
            "backup.sh",
            "checkout --quiet --detach",
            "compose pull",
            "aadhi_sdk.db migrate",
            "compose up -d --remove-orphans",
            "/readyz",
            '>> "$RELEASES"',
        ]
    ]
    assert order == sorted(order)
    for bad in ["not-a-commit", "main", "abc123"]:
        result = subprocess.run(
            ["bash", str(PLATFORM / "server" / "deploy.sh"), bad], capture_output=True, text=True
        )
        assert result.returncode != 0 and "usage" in result.stderr


def test_service_image_runs_as_an_unprivileged_user_with_brand_and_migrations() -> None:
    recipe = (PLATFORM / "docker" / "service.Dockerfile").read_text()
    assert "USER 10001:10001" in recipe
    assert (
        "AADHI_BRAND_FILE=/app/brand/brand.json" in recipe
        and "AADHI_MIGRATIONS_DIR=/app/migrations" in recipe
    )
    for name in ["web.Dockerfile", "edge.Dockerfile"]:
        text = (PLATFORM / "docker" / name).read_text()
        assert "HEALTHCHECK" in text and ":latest" not in text
    assert "USER 10001:10001" in (PLATFORM / "docker" / "web.Dockerfile").read_text()


def test_migrations_command_reads_the_image_folder_and_a_secret_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aadhi_sdk import config, db

    secret_file = tmp_path / "database_url"
    secret_file.write_text("postgresql://svc_x:pw@db/x\n")
    monkeypatch.delenv("AADHI_DATABASE_URL", raising=False)
    monkeypatch.setenv("AADHI_DATABASE_URL_FILE", str(secret_file))
    assert config.secret("AADHI_DATABASE_URL") == "postgresql://svc_x:pw@db/x"
    monkeypatch.setenv("AADHI_MIGRATIONS_DIR", str(tmp_path / "migrations"))
    assert db.migrations_directory("control") == tmp_path / "migrations"
    assert db.main(["migrate", "control"]) == 2  # the folder does not exist: refuse, do not guess
    assert db.main(["migrate", "../etc"]) == 2


@pytest.mark.req("V3-05.06")
def test_event_routes_reach_an_internal_operation_of_a_service_in_the_stack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aadhi_contracts import operations
    from aadhi_sdk.outbox import routes_from_env

    declared: set[str] = set()
    for file in (REPO / "packages/contracts/openapi").glob("*.yaml"):
        declared |= set((yaml.safe_load(file.read_text()) or {}).get("x-events") or {})
    intakes = {
        f"http://{op.owner}:8000{op.path}"
        for op in operations.OPERATIONS
        if op.internal and op.method == "POST"
    }
    for service in SERVICES:
        value = CONTAINERS[service]["environment"]["AADHI_EVENT_ROUTES"]
        monkeypatch.setenv("AADHI_EVENT_ROUTES", value)
        routes = routes_from_env()  # the relay's own parser
        assert {
            "import.trade/v1",
            "import.applied/v1",
            "trade.fill/v1",
            "account.opened/v1",
        } <= set(routes)
        # Cost analysis hears of every trade, fill and order state (services/tca).
        tca = "http://tca:8000/internal/v1/tca/events"
        for topic in ("import.trade/v1", "import.applied/v1", "trade.fill/v1", "order.state/v1"):
            assert tca in routes[topic], topic
        # The ledger hears of every order state too: it compares a finished order with its
        # books and records the result on the decision's Passport (V3-27.05).
        assert "http://ledger:8000/internal/v1/ledger/events" in routes["order.state/v1"]
        # And of every corporate action a person records, to apply it to what they hold.
        # Risk hears of it too, so both count the same shares after a split.
        for topic in ("market.corporate_action.recorded/v1", "market.corporate_action.removed/v1"):
            assert routes[topic] == [
                "http://ledger:8000/internal/v1/ledger/events",
                "http://risk:8000/internal/v1/risk/events",
            ], topic
        # Risk hears when the ledger opens a reconciliation case and when it closes it: the
        # block on new exposure must never be switched on without its way out (V3-12.02).
        for topic in ("reconcile.exception/v1", "reconcile.resolved/v1"):
            assert routes[topic] == ["http://risk:8000/internal/v1/risk/events"], topic
        assert set(routes) <= declared
        assert {url for urls in routes.values() for url in urls} <= intakes


def test_what_the_edge_talks_to_keeps_a_connection_longer_than_the_edge_uses_it() -> None:
    """A request on a connection that is just being closed is lost, and an order may not be resent."""
    edge = 120  # seconds, Caddy's own default: the edge must not set another one unseen
    assert "keepalive" not in (PLATFORM / "edge" / "Caddyfile").read_text()
    service = (PLATFORM / "docker" / "service.Dockerfile").read_text()
    web = (PLATFORM / "docker" / "web.Dockerfile").read_text()
    seconds = re.search(r"^CMD .*--timeout-keep-alive (\d+)", service, re.MULTILINE)
    milliseconds = re.search(r"\bKEEP_ALIVE_TIMEOUT=(\d+)", web)
    assert seconds and int(seconds[1]) > edge
    assert milliseconds and int(milliseconds[1]) > edge * 1000
