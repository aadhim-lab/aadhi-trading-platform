"""The nightly copy on another server: what that server accepts, and when it says "not now".

The receiver is run for real, in a folder of its own. The job "Every image starts" sets it up
on a second machine and sends a real backup to it over SSH.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import time
from pathlib import Path

import pytest

from .conftest import PLATFORM

pytestmark = [pytest.mark.req("V3-16.04"), pytest.mark.at("AT-10")]

RECEIVER = PLATFORM / "offsite" / "receiver.sh"
BACKUP = b"already encrypted " * 1000
DAY = 86400


def send(folder: Path, sent: bytes, free_mb: int = 9000) -> subprocess.CompletedProcess[bytes]:
    meminfo = folder / "meminfo"
    meminfo.write_text(f"MemTotal: 32000000 kB\nMemAvailable: {free_mb * 1024} kB\n")
    return subprocess.run(
        ["bash", str(RECEIVER), "receive"], input=sent, capture_output=True, check=False,
        env={**os.environ, "AADHI_COPIES_DIR": str(folder / "copies"), "AADHI_COPIES_MEMINFO": str(meminfo)},
    )  # fmt: skip


def request(content: bytes = BACKUP, size: int | None = None) -> bytes:
    sha = hashlib.sha256(content).hexdigest()
    return f"copy {sha} {len(content) if size is None else size}\n".encode() + content


def kept(folder: Path) -> list[Path]:
    return sorted((folder / "copies").glob("*.tar"))


def an_old_copy(folder: Path, days: float) -> Path:
    when = time.time() - days * DAY
    path = folder / "copies" / time.strftime("%Y%m%dT%H%M%SZ.tar", time.gmtime(when))
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"old")
    os.utime(path, (when, when))
    return path


def test_a_copy_arrives_whole(tmp_path: Path) -> None:
    done = send(tmp_path, request())
    assert done.returncode == 0, done.stderr
    assert done.stdout.decode().split() == ["READY", "STORED", hashlib.sha256(BACKUP).hexdigest()]
    [copy] = kept(tmp_path)
    assert copy.read_bytes() == BACKUP


def test_nothing_is_taken_while_the_server_needs_its_memory(tmp_path: Path) -> None:
    done = send(tmp_path, request(), free_mb=4095)
    assert done.returncode == 75 and b"LATER: this server needs its memory" in done.stdout
    assert kept(tmp_path) == []
    assert send(tmp_path, request(), free_mb=4096).returncode == 0, "the next try works"


def test_a_copy_stops_when_memory_runs_short_half_way(tmp_path: Path) -> None:
    content = os.urandom(20 * 1024 * 1024)  # three pieces
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemAvailable: 9000000 kB\n")
    process = subprocess.Popen(
        ["bash", str(RECEIVER), "receive"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        env={**os.environ, "AADHI_COPIES_DIR": str(tmp_path / "copies"), "AADHI_COPIES_MEMINFO": str(meminfo)},
    )  # fmt: skip
    assert process.stdin and process.stdout
    sent = request(content)
    process.stdin.write(sent[: 8 * 1024 * 1024 + 200])
    process.stdin.flush()
    meminfo.write_text("MemAvailable: 1000000 kB\n")
    assert process.wait(timeout=20) == 75
    assert b"LATER" in process.stdout.read()
    assert [p for p in (tmp_path / "copies").iterdir() if p.name != ".lock"] == []


@pytest.mark.parametrize(
    "sent",
    [
        request(size=len(BACKUP) + 1),  # cut off
        b"copy " + b"0" * 64 + f" {len(BACKUP)}\n".encode() + BACKUP,  # damaged
        b"copy ../../etc/passwd 5\nhello",
        b"rm -rf /\n",
        b"",
        request(size=21 * 1024**3),  # more than the disk space agreed on
    ],
)
def test_nothing_else_is_kept(tmp_path: Path, sent: bytes) -> None:
    done = send(tmp_path, sent)
    assert done.returncode not in (0, 75) and done.stderr
    assert kept(tmp_path) == []


def test_the_sender_can_add_one_copy_a_night_and_remove_none(tmp_path: Path) -> None:
    """Whoever takes over the sender cannot push the good copies out."""
    old = [an_old_copy(tmp_path, days) for days in (1.5, 2.5, 13)]
    assert send(tmp_path, request()).returncode == 0
    assert set(old) < set(kept(tmp_path))
    again = send(tmp_path, request(b"rubbish"))
    assert again.returncode != 0 and b"already" in again.stderr
    assert len(kept(tmp_path)) == 4


def test_old_copies_go_but_never_the_newest_three(tmp_path: Path) -> None:
    ancient = [an_old_copy(tmp_path, days) for days in (40, 30, 20, 16)]
    assert send(tmp_path, request()).returncode == 0
    assert kept(tmp_path)[:2] == [ancient[2], ancient[3]] and len(kept(tmp_path)) == 3


def test_the_receiver_says_how_it_is_without_taking_anything(tmp_path: Path) -> None:
    done = send(tmp_path, b"check\n", free_mb=100)
    assert done.returncode == 0 and done.stdout == b"OK: 100 MB of memory free, 0 copies kept\n"


def test_the_receiver_leaves_the_other_server_alone() -> None:
    """Agreed with the owner of that server: no restart and no change of its settings."""
    text = RECEIVER.read_text()
    for never in (
        "reboot",
        "systemctl restart",
        "systemctl reload",
        "sshd_config",
        "ollama",
        "/root/.ssh",
        "ufw",
        "apt",
    ):
        assert never not in text, never  # fmt: skip
