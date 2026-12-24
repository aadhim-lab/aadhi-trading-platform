"""What a secret looks like. Read by the guard on the source and by AT-09.05 on the history."""

from __future__ import annotations

import re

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
