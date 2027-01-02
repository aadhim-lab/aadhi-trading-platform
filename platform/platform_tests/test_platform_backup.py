"""Backups, run for real: dump, encrypt, restore into another database and compare.

The scripts are the ones the server runs. Here they are pointed at a throwaway PostgreSQL
instead of the database container; everything else (age encryption for two readers,
checksums, the row-by-row comparison, the monitoring timestamps) is the real path.
"""

from __future__ import annotations

import os
import secrets
import subprocess
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest
from aadhi_sdk import testing

from .conftest import PLATFORM, tool

pytestmark = [pytest.mark.req("V3-16.04", "V3-05.07"), pytest.mark.at("AT-10")]

BACKUP = PLATFORM / "backup" / "backup.sh"
RESTORE_TEST = PLATFORM / "backup" / "restore-test.sh"
MARKER = "tenant-secret-row-" + secrets.token_hex(8)


@dataclass
class Server:
    """A pretend server: its folders, its keys and its database."""

    root: Path
    source: testing.TestDatabase
    env: dict[str, str]
    owner_identity: Path

    @property
    def backups(self) -> list[Path]:
        return sorted(p for p in (self.root / "backups").iterdir() if p.name.endswith("Z"))

    def run(self, script: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(script), *args], env=self.env | env, capture_output=True, text=True
        )  # fmt: skip

    def empty_database(self) -> str:
        name = f"aadhi_restore_{secrets.token_hex(6)}"
        admin = f"postgresql://{self.source.admin_user}@{self.source.host}:{self.source.port}"
        with psycopg.connect(f"{admin}/postgres", autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{name}"')
        return f"{admin}/{name}"


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Server:
    age_keygen = tool("age-keygen")
    for name in ["age", "pg_dump", "pg_restore", "psql"]:
        tool(name)
    root = tmp_path_factory.mktemp("server")
    etc, state = root / "etc", root / "state"
    (etc / "secrets").mkdir(parents=True)
    (etc / "secrets" / "control_data_key").write_text("not-a-secret-" + MARKER)
    state.mkdir()

    def keypair(path: Path) -> str:
        subprocess.run([age_keygen, "-o", str(path)], check=True, capture_output=True)
        return next(
            line.split(": ")[1] for line in path.read_text().splitlines() if "public key" in line
        )

    owner = keypair(root / "owner.agekey")  # in real life this file is never on the server
    restore = keypair(etc / "restore-test.agekey")
    (etc / "backup-recipients.txt").write_text(f"# owner\n{owner}\n# restore test\n{restore}\n")

    source = testing.postgres().create_database()
    with psycopg.connect(source.admin_dsn, autocommit=True) as conn:
        conn.execute(
            """
            CREATE TABLE ledger.entries (tenant_id text NOT NULL, note text NOT NULL);
            ALTER TABLE ledger.entries OWNER TO svc_ledger;
            ALTER TABLE ledger.entries ENABLE ROW LEVEL SECURITY;
            ALTER TABLE ledger.entries FORCE ROW LEVEL SECURITY;
            CREATE POLICY tenant_isolation ON ledger.entries
              USING (tenant_id = shared.current_tenant_id());
            CREATE TABLE control."Odd Name" (n int);
            """
        )
        conn.execute(
            "INSERT INTO ledger.entries SELECT 'tenant_a', %s FROM generate_series(1, 250)",
            [MARKER],
        )
        conn.execute('INSERT INTO control."Odd Name" VALUES (1), (2), (3)')
    env = {
        "PATH": os.environ["PATH"],
        "AADHI_ETC": str(etc),
        "AADHI_STATE": str(state),
        "AADHI_BACKUP_DIR": str(root / "backups"),
        "AADHI_BACKUP_SOURCE_DSN": source.admin_dsn,
    }
    made = Server(root=root, source=source, env=env, owner_identity=root / "owner.agekey")
    first = made.run(BACKUP)
    assert first.returncode == 0, first.stderr + first.stdout
    return made


def test_a_backup_holds_everything_and_nothing_readable(server: Server) -> None:
    (backup,) = server.backups
    assert {p.name for p in backup.iterdir()} == {
        "database.dump.age", "roles.sql.age", "secrets.tar.age", "rows.txt", "SHA256SUMS",
    }  # fmt: skip
    for file in backup.iterdir():
        assert MARKER.encode() not in file.read_bytes(), f"{file.name} is readable"
        assert file.stat().st_mode & 0o077 == 0, f"{file.name} is readable by others"
    for sealed in backup.glob("*.age"):
        assert sealed.read_bytes().startswith(b"age-encryption.org/v1")
    rows = dict(line.rsplit(" ", 1) for line in (backup / "rows.txt").read_text().splitlines())
    assert rows["ledger.entries"] == "250"
    assert rows['control."Odd Name"'] == "3"
    assert not list((server.root / "backups").glob(".partial-*"))
    written = server.root / "state" / "metrics" / "backup.prom"
    metric = written.read_text()
    assert written.stat().st_mode & 0o777 == 0o644  # the monitoring reads it as another user
    assert "aadhi_backup_last_success_timestamp_seconds " in metric
    # No second location is configured here, and the script does not pretend otherwise.
    assert not (server.root / "state" / "metrics" / "backup_offsite.prom").exists()


def test_the_owner_can_open_a_backup_without_the_server(server: Server) -> None:
    (backup,) = server.backups
    opened = subprocess.run(
        ["age", "--decrypt", "-i", str(server.owner_identity), str(backup / "secrets.tar.age")],
        capture_output=True, check=True,
    )  # fmt: skip
    assert MARKER.encode() in opened.stdout
    stranger = server.root / "stranger.agekey"
    subprocess.run(["age-keygen", "-o", str(stranger)], check=True, capture_output=True)
    refused = subprocess.run(
        ["age", "--decrypt", "-i", str(stranger), str(backup / "database.dump.age")],
        capture_output=True,
    )  # fmt: skip
    assert refused.returncode != 0 and MARKER.encode() not in refused.stdout


def test_restore_test_brings_back_the_same_rows_with_their_owners_and_policies(
    server: Server,
) -> None:
    target = server.empty_database()
    result = server.run(RESTORE_TEST, AADHI_RESTORE_TARGET_DSN=target)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "tables match" in result.stdout
    with psycopg.connect(target) as conn:
        assert conn.execute("SELECT count(*), min(note) FROM ledger.entries").fetchone() == (
            250,
            MARKER,
        )
        owner, forced = conn.execute(
            "SELECT tableowner, c.relforcerowsecurity FROM pg_tables t JOIN pg_class c ON c.relname = t.tablename"
            " WHERE schemaname = 'ledger' AND tablename = 'entries'"
        ).fetchone()  # type: ignore[misc]
        assert (owner, forced) == ("svc_ledger", True)
        assert conn.execute(
            "SELECT count(*) FROM pg_policies WHERE tablename = 'entries'"
        ).fetchone() == (1,)
    metric = (server.root / "state" / "metrics" / "restore_test.prom").read_text()
    assert "aadhi_restore_test_last_success_timestamp_seconds " in metric


def test_restore_test_fails_when_rows_are_missing(server: Server) -> None:
    (backup,) = server.backups
    doctored = server.root / "doctored" / backup.name
    doctored.parent.mkdir(exist_ok=True)
    subprocess.run(["cp", "-r", str(backup), str(doctored)], check=True)
    rows = (doctored / "rows.txt").read_text().replace("ledger.entries 250", "ledger.entries 251")
    (doctored / "rows.txt").write_text(rows)
    subprocess.run(
        "sha256sum -- ./*.age rows.txt > SHA256SUMS", shell=True, cwd=doctored, check=True
    )
    metric = server.root / "state" / "metrics" / "restore_test.prom"
    metric.unlink(missing_ok=True)
    result = server.run(
        RESTORE_TEST, str(doctored), AADHI_RESTORE_TARGET_DSN=server.empty_database()
    )
    assert result.returncode != 0
    assert "does not match" in result.stderr
    assert not metric.exists()


def test_restore_test_refuses_a_damaged_backup(server: Server) -> None:
    (backup,) = server.backups
    damaged = server.root / "damaged" / backup.name
    damaged.parent.mkdir(exist_ok=True)
    subprocess.run(["cp", "-r", str(backup), str(damaged)], check=True)
    blob = bytearray((damaged / "database.dump.age").read_bytes())
    blob[len(blob) // 2] ^= 0xFF
    (damaged / "database.dump.age").write_bytes(bytes(blob))
    result = server.run(
        RESTORE_TEST, str(damaged), AADHI_RESTORE_TARGET_DSN=server.empty_database()
    )
    assert result.returncode != 0
    assert "damaged" in result.stderr


def test_backup_refuses_to_run_without_the_owners_key(server: Server, tmp_path: Path) -> None:
    empty = tmp_path / "recipients.txt"
    empty.write_text("# nothing yet\n")
    result = server.run(BACKUP, AADHI_BACKUP_RECIPIENTS=str(empty))
    assert result.returncode != 0
    assert len(server.backups) == 1


SAID = {
    # What the database answers, one look after the other, and the error that follows.
    "on their way": (["2", "1"], None),
    "stuck": (["2"] * 15, "2 pieces of the change log are waiting inside the database"),
    "no answer": ([""], "does not say how many"),
}


@pytest.mark.parametrize("case", SAID)
def test_the_change_log_waits_for_pieces_that_are_on_their_way(
    server: Server, tmp_path: Path, case: str
) -> None:
    """A full copy finishes several pieces at once, and the database hands them over one after
    another. Only pieces that stay inside are an error, and no answer never counts as safe."""
    answers, error = SAID[case]
    state, tools, asked = tmp_path / "state", tmp_path / "tools", tmp_path / "asked"
    wal = state / "wal"
    wal.mkdir(parents=True)
    tools.mkdir()
    asked.touch()
    piece = "0000000100000000000000A{}"
    (wal / piece.format(0)).write_text(MARKER)
    (tmp_path / "answers").write_text("".join(f"{a}\n" for a in answers))
    # Hands over one more piece at every look, just before it answers.
    (tools / "psql").write_text(
        f"#!/bin/sh\ncat >/dev/null\necho >> '{asked}'\nn=$(grep -c '' '{asked}')\n"
        f'echo piece > "{wal}/{piece.format("$(printf %X $n)")}"\n'
        f"sed -n \"${{n}}p\" '{tmp_path}/answers'\n"
    )
    (tools / "sleep").write_text("#!/bin/sh\n")  # the wait itself proves nothing
    for name in ["psql", "sleep"]:
        (tools / name).chmod(0o755)
    done = server.run(
        PLATFORM / "backup" / "ship-log.sh",
        PATH=f"{tools}:{os.environ['PATH']}", AADHI_STATE=str(state),
        AADHI_BACKUP_DIR=str(tmp_path / "backups"),
    )  # fmt: skip
    looks = len(asked.read_text().splitlines())
    assert looks == len(answers)
    shipped = {p.name for p in (tmp_path / "backups/log/wal").iterdir()}
    safe = state / "metrics" / "log_shipped.prom"
    if error is None:
        assert done.returncode == 0, done.stderr
        assert safe.exists()
        # Also the piece that came out after the last look at the folder.
        assert shipped == {f"{piece.format(n)}.gz.age" for n in range(looks + 1)}
        assert list(wal.iterdir()) == []
    else:
        assert done.returncode != 0
        assert error in done.stderr
        assert not safe.exists()
        assert len(shipped) == looks  # what it did hand over by then is safe all the same
