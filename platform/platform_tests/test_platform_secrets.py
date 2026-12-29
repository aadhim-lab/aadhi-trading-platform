"""The server's secret setup, run for real in a scratch folder.

It must make what the services actually accept: the checks below load the generated files
with the same code the control service uses in production.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from aadhi_control.settings import Settings

from .conftest import PLATFORM, missing, tool

pytestmark = [pytest.mark.req("V3-15.01"), pytest.mark.at("AT-09")]

SCRIPT = PLATFORM / "server" / "init-secrets.sh"
SERVICES = sorted(p.name for p in (PLATFORM.parent / "services").iterdir() if p.is_dir())


def _as_root(*command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """The script sets file owners, so it needs root, as it has on the server."""
    if os.geteuid() == 0:
        return subprocess.run(command, env=os.environ | env, capture_output=True, text=True)
    if shutil.which("sudo") is None:
        missing("root or sudo")
    assignments = [f"{k}={v}" for k, v in env.items()] + [f"PATH={os.environ['PATH']}"]
    return subprocess.run(
        ["sudo", "-n", "env", *assignments, *command], capture_output=True, text=True
    )


@pytest.fixture(scope="module")
def etc(tmp_path_factory: pytest.TempPathFactory) -> Path:
    for name in ["age-keygen", "openssl"]:
        tool(name)
    root = tmp_path_factory.mktemp("etc")
    (root / "secrets").mkdir()
    # The passport keys come from the passport image on the server; here they exist already.
    (root / "secrets" / "passport_keys").write_text('{"not-a-secret": "stand-in"}\n')
    first = _as_root("bash", str(SCRIPT), env={"AADHI_ETC": str(root)})
    assert first.returncode == 0, first.stderr + first.stdout
    _as_root("chmod", "-R", "a+rX", str(root), env={})
    return root


def test_every_file_is_private_and_made_once(etc: Path) -> None:
    secrets_dir = etc / "secrets"
    names = {p.name for p in secrets_dir.iterdir()}
    expected = {
        "postgres_admin_password", "postgres_monitor_password", "redis_password",
        "control_signing_key", "control_data_key", "control_service_secret_hashes", "passport_keys",
        "risk_signing_key", "smtp_password",
        *(f"database_url_{s}" for s in SERVICES),
        *(f"service_secret_{s}" for s in SERVICES),
    }  # fmt: skip
    assert names == expected
    before = {p.name: p.read_bytes() for p in secrets_dir.iterdir()}
    again = _as_root("bash", str(SCRIPT), env={"AADHI_ETC": str(etc)})
    assert again.returncode == 0, again.stderr
    assert "(0 new)" in again.stdout
    _as_root("chmod", "-R", "a+rX", str(etc), env={})
    assert {p.name: p.read_bytes() for p in secrets_dir.iterdir()} == before
    assert len(
        {v for k, v in before.items() if k.startswith(("database_url_", "service_secret_"))}
    ) == 2 * len(SERVICES)


def test_the_control_service_accepts_what_was_made(
    etc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets_dir = etc / "secrets"
    monkeypatch.setenv("AADHI_ENV", "production")
    for variable, file in {
        "AADHI_CONTROL_SIGNING_KEY": "control_signing_key",
        "AADHI_CONTROL_DATA_KEY": "control_data_key",
        "AADHI_CONTROL_SERVICE_SECRET_HASHES": "control_service_secret_hashes",
        "AADHI_DATABASE_URL": "database_url_control",
    }.items():
        monkeypatch.delenv(variable, raising=False)
        monkeypatch.setenv(f"{variable}_FILE", str(secrets_dir / file))
    settings = Settings.from_env()
    assert settings.missing_secrets == []
    assert settings.database_url and settings.database_url.startswith("postgresql://svc_control:")
    assert set(settings.service_secret_hashes) == set(SERVICES)
    for service, digest in settings.service_secret_hashes.items():
        value = (secrets_dir / f"service_secret_{service}").read_text().strip()
        assert hashlib.sha256(value.encode()).hexdigest() == digest
    json.loads((secrets_dir / "control_service_secret_hashes").read_text())


def test_the_risk_service_accepts_its_signing_key(etc: Path) -> None:
    from aadhi_risk.signing import HaltSigner

    HaltSigner.from_pem((etc / "secrets" / "risk_signing_key").read_text())


def test_each_service_signs_in_to_the_database_as_itself(etc: Path) -> None:
    for service in SERVICES:
        url = (etc / "secrets" / f"database_url_{service}").read_text().strip()
        assert url.startswith(f"postgresql://svc_{service}:") and url.endswith(
            "@postgres:5432/aadhi_quant"
        )


def test_the_servers_key_is_of_the_owners_kind_so_a_backup_opens_with_either(
    tmp_path: Path,
) -> None:
    """Newer versions of age make post-quantum keys (age1pq1...), and no file can be encrypted
    for one of those and an ordinary key together."""
    for name in ["age", "age-keygen", "openssl"]:
        tool(name)
    owner = tmp_path / "owner.agekey"
    made = subprocess.run(["age-keygen", "-pq", "-o", str(owner)], capture_output=True)
    if made.returncode != 0:
        missing("an age that knows post-quantum keys (platform/server/install-age.sh)")
    root = tmp_path / "etc"
    (root / "secrets").mkdir(parents=True)
    (root / "secrets" / "passport_keys").write_text("{}\n")
    public = subprocess.run(["age-keygen", "-y", str(owner)], check=True, capture_output=True)
    recipients = root / "backup-recipients.txt"
    recipients.write_bytes(public.stdout)
    done = _as_root("bash", str(SCRIPT), env={"AADHI_ETC": str(root)})
    assert done.returncode == 0, done.stderr + done.stdout
    _as_root("chmod", "-R", "a+rX", str(root), env={})
    sealed = subprocess.run(
        ["age", "-R", str(recipients)], input=b"a backup", check=True, capture_output=True
    ).stdout
    for identity in (owner, root / "restore-test.agekey"):
        opened = subprocess.run(
            ["age", "-d", "-i", str(identity)], input=sealed, check=True, capture_output=True
        )
        assert opened.stdout == b"a backup"


def test_the_server_becomes_a_reader_of_backups_without_replacing_the_owner(etc: Path) -> None:
    recipients = (etc / "backup-recipients.txt").read_text()
    assert recipients.count("age1") == 1
    assert (etc / "restore-test.agekey").read_text().count("AGE-SECRET-KEY-") == 1


def test_a_new_value_of_a_secret_starts_the_services_again(tmp_path: Path) -> None:
    """Docker compose leaves a container alone when only the content of its secret file
    changed, so ``deploy.sh`` after a rotation left the old value in use."""

    def changed() -> str:
        done = subprocess.run(
            ["bash", "-c", f'. "{PLATFORM}/server/lib.sh"; secrets_changed'],
            env=os.environ | {"AADHI_SECRETS_DIR": str(tmp_path)}, capture_output=True, text=True, check=True,
        )  # fmt: skip
        return done.stdout.strip()

    for number, name in enumerate(["risk_signing_key", "smtp_password"]):
        (tmp_path / name).write_text("one\n")
        os.utime(tmp_path / name, (1000 + number, 1000 + number))
    before = changed()
    assert before.startswith("1001.")
    # Written anew by every deployment, with the same content.
    (tmp_path / "control_service_secret_hashes").write_text("{}\n")
    assert changed() == before, "a release must not look like a rotation"
    (tmp_path / "risk_signing_key").write_text("two\n")
    assert changed() != before

    deploy = (PLATFORM / "server/deploy.sh").read_text()
    made, told, up = (
        deploy.index(step)
        for step in ("init-secrets.sh", "export AADHI_LAST_ROTATION", "\ncompose up")
    )
    assert made < told < up
    stack = yaml.safe_load((PLATFORM / "compose/docker-compose.server.yml").read_text())
    for service in SERVICES:
        assert "AADHI_LAST_ROTATION" in stack["services"][service]["environment"], service
