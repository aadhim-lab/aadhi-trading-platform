"""The server fetches the release approved on main, and a new server prepares itself.

These run the real scripts against a throwaway repository, with the commands that would
touch a server (docker, deploy, roll back) replaced. The job "Every image starts" runs
follow-release.sh with nothing replaced.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from .conftest import PLATFORM, REPO

pytestmark = [pytest.mark.req("V3-16.03"), pytest.mark.at("AT-10")]

SERVER = PLATFORM / "server"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexampleexampleexampleexampleexampleexample me@laptop"


def script(path: Path, body: str) -> None:
    path.write_text(f"#!/usr/bin/env bash\n{body}\n")
    path.chmod(0o755)


@dataclass
class Server:
    root: Path
    origin: Path

    @property
    def state(self) -> Path:
        return self.root / "state"

    def git(self, *args: str) -> str:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        return subprocess.run(
            ["git", *who, "-C", str(self.origin), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def approve(self, commit: str) -> None:
        (self.origin / "platform" / "release").write_text(f"# the release\n{commit}\n")
        self.commit("approve")

    def follow(self, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self.root / "bin" / "follow-release.sh")],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
                "AADHI_ETC": str(self.root / "etc"),
                "AADHI_STATE": str(self.state),
                "AADHI_REPO": str(self.root / "repo"),
                "MISSING": "",
                **env,
            },
        )

    def releases(self) -> list[str]:
        log = self.state / "releases.log"
        return (
            [line.split(" ", 1)[1] for line in log.read_text().splitlines()] if log.exists() else []
        )

    def alarm(self) -> str:
        return (self.state / "metrics" / "release.prom").read_text().split()[-1]


@pytest.fixture
def server(tmp_path: Path) -> Server:
    made = Server(tmp_path, tmp_path / "origin")
    (made.origin / "platform" / "server").mkdir(parents=True)
    for name in ("follow-release.sh", "rollback.sh", "lib.sh"):
        shutil.copy(SERVER / name, made.origin / "platform" / "server" / name)
    (made.origin / "platform" / "release").write_text("# nothing yet\n")
    made.git("init", "-q", "-b", "main")
    made.commit("first")
    subprocess.run(["git", "clone", "-q", str(made.origin), str(tmp_path / "repo")], check=True)

    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name in ("follow-release.sh", "rollback.sh", "lib.sh"):
        shutil.copy(SERVER / name, bin_ / name)
    script(bin_ / "docker", 'case "$*" in *"$MISSING"*) [ -z "$MISSING" ] || exit 1 ;; esac')
    script(bin_ / "id", "echo 0")
    # Behaves like deploy.sh towards the two files the others read.
    script(
        bin_ / "deploy.sh",
        '[ "$1" != "${STOPS_EARLY:-}" ] || exit 1\n'
        'echo "$1" > "$AADHI_STATE/release-started"\n'
        '[ "$1" != "${BROKEN:-}" ] || exit 1\n'
        'echo "now $1 ${2:-deploy}" >> "$AADHI_STATE/releases.log"\n'
        'rm "$AADHI_STATE/release-started"',
    )
    (tmp_path / "etc" / "alertmanager").mkdir(parents=True)
    (tmp_path / "etc" / "server.env").write_text(
        "AADHI_REGISTRY=r\nAADHI_ACME_EMAIL=a@example.com\n"
    )
    (tmp_path / "etc" / "alertmanager" / "alertmanager.yml").write_text("route: {}\n")
    (tmp_path / "etc" / "backup-recipients.txt").write_text("age1owner\n")
    made.state.mkdir()
    (made.state / "bootstrapped").write_text("now\n")
    return made


def test_nothing_is_deployed_until_a_release_is_approved(server: Server) -> None:
    done = server.follow()
    assert done.returncode == 0 and "No release is approved yet" in done.stdout
    assert server.releases() == []


@pytest.mark.parametrize("gone", ["alertmanager/alertmanager.yml", "backup-recipients.txt"])
def test_nothing_is_deployed_unwatched_or_without_the_owners_backup_key(
    server: Server, gone: str
) -> None:
    server.approve(server.commit("a release"))
    (server.root / "etc" / gone).unlink()
    done = server.follow()
    assert done.returncode == 0 and "Waiting for the owner" in done.stdout
    assert server.releases() == []


def test_an_approved_release_is_deployed_once(server: Server) -> None:
    release = server.commit("a release")
    server.approve(release)
    assert server.follow().returncode == 0
    assert server.follow().returncode == 0
    assert server.releases() == [f"{release} deploy"] and server.alarm() == "0"


def test_a_release_that_does_not_start_is_undone_and_not_tried_again(server: Server) -> None:
    good, bad = server.commit("good"), server.commit("bad")
    server.approve(good)
    server.follow()
    server.approve(bad)
    done = server.follow(BROKEN=bad)
    assert done.returncode != 0 and "The release before it runs again" in done.stderr
    assert server.releases() == [f"{good} deploy", f"{good} --rollback"]
    assert "not tried again" in server.follow(BROKEN=bad).stdout
    assert len(server.releases()) == 2 and server.alarm() == "1"


def test_a_deployment_that_changed_nothing_is_tried_again(server: Server) -> None:
    good, late = server.commit("good"), server.commit("late")
    server.approve(good)
    server.follow()
    server.approve(late)
    assert server.follow(STOPS_EARLY=late).returncode != 0
    assert server.releases() == [f"{good} deploy"] and server.alarm() == "1"
    assert server.follow().returncode == 0
    assert server.releases()[-1] == f"{late} deploy" and server.alarm() == "0"


def test_a_release_without_its_images_changes_nothing(server: Server) -> None:
    release = server.commit("a release")
    server.approve(release)
    done = server.follow(MISSING=f"passport:{release}")
    assert done.returncode != 0 and "build it first" in done.stderr
    assert server.releases() == []


def test_only_one_full_commit_is_accepted(server: Server) -> None:
    release = server.commit("a release")
    for wrong in ("main", release[:12], f"{release}\n{release}", "0" * 40):
        server.approve(wrong)
        assert server.follow().returncode != 0, wrong
    assert server.releases() == []


def test_the_release_file_names_at_most_one_commit() -> None:
    lines = (PLATFORM / "release").read_text().splitlines()
    commits = [line for line in lines if line.strip() and not line.startswith("#")]
    assert len(commits) <= 1 and all(re.fullmatch("[0-9a-f]{40}", c) for c in commits)


def make(*changes: tuple[str, str]) -> subprocess.CompletedProcess[str]:
    given = {
        "--repository": "Owner/name",
        "--commit": "a" * 40,
        "--ssh-key": KEY,
        "--notices": "ops@example.com",
        **dict(changes),
    }
    args = [part for pair in given.items() for part in pair]
    return subprocess.run(
        [str(SERVER / "make-first-boot.sh"), *args], capture_output=True, text=True
    )


def test_the_first_boot_script_is_whole_and_prepares_before_anything_else(tmp_path: Path) -> None:
    made = make()
    assert made.returncode == 0, made.stderr
    file = tmp_path / "first-boot.sh"
    file.write_text(made.stdout)
    subprocess.run(["bash", "-n", str(file)], check=True)
    assert KEY in made.stdout and "ghcr.io/%s" in made.stdout and len(made.stdout) < 48_000
    assert 'bootstrap.sh" --new-server' in made.stdout and "deploy.sh" not in made.stdout


@pytest.mark.parametrize(
    "change",
    [
        ("--repository", "owner/name'; reboot; '"),
        ("--commit", "main"),
        ("--ssh-key", "not a key"),
        ("--ssh-key", KEY + "\nssh-ed25519 AAAA other@host"),
        ("--ssh-key", KEY + "' ; reboot"),
        ("--notices", "a@example.com$(reboot)"),
        ("--backup-key", "age1cutoffcutoffcutoff"),
        ("--backup-key", "AGE-SECRET-KEY-1EXAMPLE"),
    ],
)
def test_nothing_but_plain_values_gets_into_the_first_boot_script(change: tuple[str, str]) -> None:
    made = make(change)
    assert made.returncode != 0 and made.stdout == ""


def finish(
    tmp_path: Path, typed: str, smtp: str = "127.0.0.1:1"
) -> subprocess.CompletedProcess[str]:
    (tmp_path / "bin").mkdir(exist_ok=True)
    script(tmp_path / "bin" / "id", "echo 0")
    (tmp_path / "etc" / "alertmanager").mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [str(SERVER / "finish-setup.sh"), "--mailbox", "ops@example.com", "--smtp", smtp],
        input=typed,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "AADHI_ETC": str(tmp_path / "etc"),
            "AADHI_STATE": str(tmp_path / "state"),
        },
    )


def test_the_private_half_of_the_backup_key_is_refused(tmp_path: Path) -> None:
    done = finish(tmp_path, "AGE-SECRET-KEY-1EXAMPLE\n")
    assert done.returncode != 0 and "PRIVATE half" in done.stderr
    assert not (tmp_path / "etc" / "backup-recipients.txt").exists()


def test_a_mailbox_that_cannot_send_is_not_saved(tmp_path: Path, age_public_key: str) -> None:
    done = finish(tmp_path, f"{age_public_key}\nwrong-password\n")
    assert done.returncode != 0 and "was not saved" in done.stderr
    assert "wrong-password" not in done.stdout + done.stderr
    assert age_public_key in (tmp_path / "etc" / "backup-recipients.txt").read_text()
    assert list((tmp_path / "etc" / "alertmanager").iterdir()) == []


def customer_mailbox(tmp_path: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "bin").mkdir(exist_ok=True)
    script(tmp_path / "bin" / "id", "echo 0")
    script(tmp_path / "bin" / "chown", "exit 0")
    etc = tmp_path / "etc"
    (etc / "secrets").mkdir(parents=True, exist_ok=True)
    (etc / "alertmanager").mkdir(exist_ok=True)
    (etc / "alertmanager" / "alertmanager.yml").write_text("auth_username: ops@example.com\n")
    if not (etc / "server.env").exists():
        (etc / "server.env").write_text("AADHI_REGISTRY=r\nAADHI_SMTP_HOST=old.example.com\n")
        (etc / "secrets" / "smtp_password").write_text("old")
    return subprocess.run(
        [str(SERVER / "customer-mailbox.sh"), *arguments],
        input="wrong-password\n",
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "AADHI_ETC": str(etc),
            "AADHI_SECRETS_DIR": str(etc / "secrets"),
            "AADHI_STATE": str(tmp_path / "state"),
        },
    )


@pytest.mark.req("V3-06.13")
@pytest.mark.parametrize(
    ("arguments", "says"),
    [
        (["--mailbox", "a@example.com", "--smtp", "smtp.invalid"], "Nothing was changed"),
        (["--mailbox", "ops@example.com", "--smtp", "smtp.invalid"], "server's own alarms"),
        (["--mailbox", "a@example.com", "--smtp", "x.example.com;reboot"], "usage"),
        (["--mailbox", "a@example.com", "--smtp", "x.example.com:465"], "usage"),
        (["--off", "--mailbox", "a@example.com"], "usage"),
        ([], "usage"),
    ],
)
def test_a_customer_mailbox_that_is_not_right_changes_nothing(
    tmp_path: Path, arguments: list[str], says: str
) -> None:
    done = customer_mailbox(tmp_path, *arguments)
    assert done.returncode != 0 and says in done.stderr
    assert "wrong-password" not in done.stdout + done.stderr
    assert (tmp_path / "etc" / "secrets" / "smtp_password").read_text() == "old"
    assert "old.example.com" in (tmp_path / "etc" / "server.env").read_text()
    assert not list((tmp_path / "etc").glob(".mailbox*"))


@pytest.mark.req("V3-06.13")
def test_customer_mail_is_switched_off_with_one_word(tmp_path: Path) -> None:
    done = customer_mailbox(tmp_path, "--off")
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "etc" / "secrets" / "smtp_password").read_text() == "not-set"
    assert (tmp_path / "etc" / "server.env").read_text() == "AADHI_REGISTRY=r\n"


PASTED = "what-a-person-pastes-in-this-test"


def upstox_token(
    tmp_path: Path, *arguments: str, typed: str = PASTED, accepted: bool = True
) -> subprocess.CompletedProcess[str]:
    (tmp_path / "bin").mkdir(exist_ok=True)
    (tmp_path / "secrets").mkdir(exist_ok=True)
    script(tmp_path / "bin" / "id", "echo 0")
    script(tmp_path / "bin" / "chown", "exit 0")
    # Stands in for the data service: notes how it was called and what came in.
    script(
        tmp_path / "bin" / "docker",
        f'if [ "$1" = ps ]; then echo data1; exit 0; fi\n'
        f'echo "$*" >> {tmp_path}/called; cat > {tmp_path}/came-in; exit {0 if accepted else 3}',
    )
    return subprocess.run(
        [str(SERVER / "upstox-token.sh"), *arguments],
        input=f"{typed}\n",
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "AADHI_SECRETS_DIR": str(tmp_path / "secrets"),
        },
    )


@pytest.mark.req("V3-15.01")
def test_an_upstox_token_is_saved_only_when_it_was_accepted(tmp_path: Path) -> None:
    refused = upstox_token(tmp_path, accepted=False)
    assert refused.returncode != 0 and "Nothing was changed" in refused.stderr
    assert list((tmp_path / "secrets").iterdir()) == []
    done = upstox_token(tmp_path)
    assert done.returncode == 0, done.stderr
    [saved] = (tmp_path / "secrets").iterdir()
    assert saved.name == "upstox_token" and saved.read_text() == PASTED
    assert saved.stat().st_mode & 0o777 == 0o400
    assert (tmp_path / "came-in").read_text() == PASTED
    # Never on a command line and never on the screen.
    said = refused.stdout + refused.stderr + done.stdout + done.stderr
    assert PASTED not in (tmp_path / "called").read_text() + said
    # A new one that is refused leaves the old one, and --off removes it.
    assert upstox_token(tmp_path, typed=f"{PASTED}2", accepted=False).returncode != 0
    assert saved.read_text() == PASTED and len(list((tmp_path / "secrets").iterdir())) == 1
    assert upstox_token(tmp_path, "--check").returncode == 0
    assert (tmp_path / "came-in").read_text() == saved.read_text() == PASTED
    assert upstox_token(tmp_path, "--off").returncode == 0 and not saved.exists()
    assert "no token is saved" in upstox_token(tmp_path, "--check").stderr


@pytest.mark.req("V3-15.01")
@pytest.mark.parametrize("arguments", [["--on"], [PASTED], ["--off", "--check"]])
def test_an_upstox_token_is_never_taken_from_the_command_line(
    tmp_path: Path, arguments: list[str]
) -> None:
    done = upstox_token(tmp_path, *arguments)
    assert done.returncode != 0 and "usage" in done.stderr and PASTED not in done.stderr


def test_a_load_window_sends_no_customer_mail() -> None:
    left_out = re.search(r"grep -vE '(\^\(AADHI_[^']*)'", (SERVER / "load-window.sh").read_text())
    assert left_out
    for name in ("AADHI_SMTP_HOST", "AADHI_SMTP_USERNAME", "AADHI_SMTP_FROM"):
        assert re.match(left_out[1], f"{name}=x"), name


@pytest.fixture
def age_public_key() -> str:
    from .conftest import tool

    tool("age")
    private = subprocess.run([tool("age-keygen")], check=True, capture_output=True, text=True)
    return subprocess.run(
        ["age-keygen", "-y"], input=private.stdout, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_the_mailbox_of_the_example_is_fully_replaced() -> None:
    example = (PLATFORM / "monitoring" / "alertmanager.example.yml").read_text()
    finish_setup = (SERVER / "finish-setup.sh").read_text()
    for value in set(re.findall(r"[\w@.]*example\.com(?::\d+)?", example)):
        assert re.escape(value).replace(r"\@", "@") in finish_setup, value


def test_the_timer_that_follows_releases_is_installed() -> None:
    bootstrap = (SERVER / "bootstrap.sh").read_text()
    enabled = next(
        x for x in bootstrap.splitlines() if x.startswith("systemctl enable --now aadhi-")
    )
    assert "aadhi-release.timer" in enabled and "$HERE/aadhi-release.service" in bootstrap
    unit = (SERVER / "aadhi-release.service").read_text()
    path = re.search(r"^ExecStart=/opt/aadhi/repo/(\S+)$", unit, re.M)
    assert path and (REPO / path[1]).stat().st_mode & 0o111


# -- moving to another server (the move itself is rehearsed by platform/ci/stack-check.sh) --


def move(folder: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SERVER / "move.sh"), *arguments],
        env={**os.environ, "AADHI_ETC": str(folder / "etc"), "AADHI_STATE": str(folder / "state")},
        capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("ssh_key", "reader"),
    [
        ("", ""),
        ("ssh-ed25519 AAAA", ""),
        ('ssh-ed25519 AAAA" command="sh', "age1abc"),
        ("ssh-ed25519 AAAA\nssh-ed25519 BBBB", "age1abc"),
        ("ssh-ed25519 AAAA", "age1abc\nage1def"),
    ],
)
def test_a_move_takes_plain_keys_only(tmp_path: Path, ssh_key: str, reader: str) -> None:
    done = move(tmp_path, "allow", ssh_key, reader)
    assert done.returncode != 0 and "usage:" in done.stderr
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("address", ["", "host;id", "-v", "host:22x"])
def test_a_move_takes_a_plain_address_only(tmp_path: Path, address: str) -> None:
    done = move(tmp_path, "from", address)
    assert done.returncode != 0 and "usage:" in done.stderr


@pytest.mark.parametrize("marker", ["moving-in", "moved-away"])
def test_no_release_starts_during_or_after_a_move(server: Server, marker: str) -> None:
    server.approve(server.commit("a release"))
    (server.state / marker).touch()
    done = server.follow()
    assert done.returncode == 0 and "Nothing was deployed" in done.stdout
