"""Reading configuration that may be secret.

On the server a secret is a file mounted by the secret store, named by ``<NAME>_FILE``; in
development it may be a plain environment variable. A secret is never given a default.
"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["secret"]


def secret(name: str) -> str | None:
    """Value of ``name``: the content of the file named by ``name_FILE`` if that is set,
    otherwise the environment variable. None when neither is set or the value is empty."""
    file = os.environ.get(f"{name}_FILE", "").strip()
    if file:
        return Path(file).read_text(encoding="utf-8").strip() or None
    return os.environ.get(name, "").strip() or None
