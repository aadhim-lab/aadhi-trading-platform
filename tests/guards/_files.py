"""Shared helpers for the repository guards."""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CODE_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".dart",
    ".go",
    ".rs",
    ".kt",
    ".swift",
}
CONFIG_SUFFIXES = {".yaml", ".yml", ".json", ".toml", ".env", ".sh", ".sql", ".tf"}


def tracked_files() -> list[Path]:
    """Files git tracks or would track (so untracked work in progress is checked too)."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=REPO, capture_output=True, text=True, check=True,
    )  # fmt: skip
    return [REPO / line for line in out.stdout.splitlines() if (REPO / line).is_file()]


def source_files(*, include_config: bool = False) -> list[Path]:
    wanted = CODE_SUFFIXES | (CONFIG_SUFFIXES if include_config else set())
    return [
        path
        for path in tracked_files()
        if path.suffix in wanted
        and "tests/guards" not in path.as_posix()
        and "node_modules" not in path.parts
    ]


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()
