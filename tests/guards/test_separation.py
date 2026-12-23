"""Guard: completely separate from the existing AADHI platform, and no secrets in the repo.

Evidence for V3-05.12 (own domain, database, network and keys).
"""

from __future__ import annotations

import re

import pytest

from ._files import read, rel, source_files, tracked_files

pytestmark = [pytest.mark.req("V3-05.12"), pytest.mark.at("AT-09")]

# Hosts of the existing AADHI platform and its sister products. This project may use
# quant.aadhi.io only.
EXISTING_PLATFORM = [
    r"aadhi\.online", r"aadhi\.shop", r"intelliaadhi", r"svachhya", r"bdtask-demo",
    r"(?<!quant\.)(?<![a-z0-9@-])aadhi\.io",
]  # fmt: skip
SECRET_PATTERNS = {
    r"-----BEGIN (RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----": "private key",
    r"\bAKIA[0-9A-Z]{16}\b": "AWS access key",
    r"\bgh[pousr]_[A-Za-z0-9]{36,}\b": "GitHub token",
    r"\bsk-(ant-|live-|proj-)?[A-Za-z0-9_\-]{32,}\b": "API secret key",
    r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b": "Slack token",
    r"(?i)\b(password|passwd|secret|api_key|apikey|token)\b\s*[:=]\s*['\"][^'\"\s${}<>]{12,}['\"]": "hard-coded credential",
}
SECRET_ALLOWED_VALUES = re.compile(
    r"change-?me|example|dummy|placeholder|local-?dev|not-a-secret", re.I
)
SECRET_FILE_NAMES = re.compile(
    r"(^|/)(\.env(\..+)?|id_rsa|id_ed25519|.*\.(pem|p12|jks|keystore|mobileprovision))$"
)


def test_no_reference_to_the_existing_aadhi_platform() -> None:
    problems = []
    for path in tracked_files():
        if "tests/guards" in rel(path) or path.suffix in {".png", ".svg", ".csv", ".lock"}:
            continue
        if path.name in {"pnpm-lock.yaml", "uv.lock"}:
            continue
        text = read(path)
        for pattern in EXISTING_PLATFORM:
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                problems.append(f"{rel(path)}: {match.group(0)}")
    assert not problems, "existing AADHI platform referenced:\n  " + "\n  ".join(problems)


def test_no_secret_files_are_tracked() -> None:
    bad = [
        rel(p) for p in tracked_files()
        if SECRET_FILE_NAMES.search(rel(p)) and not rel(p).endswith(".env.example")
    ]  # fmt: skip
    assert not bad, f"secret files must never be committed: {bad}"


def test_no_credentials_in_source() -> None:
    problems = []
    for path in source_files(include_config=True):
        if "/tests/" in rel(path) or rel(path).startswith("tests/"):
            continue
        for number, line in enumerate(read(path).splitlines(), start=1):
            for pattern, what in SECRET_PATTERNS.items():
                match = re.search(pattern, line)
                if match and not SECRET_ALLOWED_VALUES.search(match.group(0)):
                    problems.append(f"{rel(path)}:{number}: {what}")
    assert not problems, "possible secrets:\n  " + "\n  ".join(problems)
