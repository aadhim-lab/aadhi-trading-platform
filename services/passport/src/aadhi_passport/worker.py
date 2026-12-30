"""What runs in a process of its own to check records (``checker.py``).

It is started fresh and not as a copy of the service, imports the verifier only, and is given
a file and the public keys. Nothing here may import the service or the signer.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Any

from aadhi_passport.keys import KeyRing
from aadhi_passport.verifier import verify_text

__all__ = ["check", "settle"]


def settle() -> None:
    """Before the first check: forget the settings of the service, let the signer go first and,
    should memory run out, be the process that ends."""
    os.environ.clear()
    os.nice(10)
    with contextlib.suppress(OSError):  # only Linux has it
        Path("/proc/self/oom_score_adj").write_text("1000")


def check(text: bytes, keys: dict[str, Any]) -> dict[str, Any]:
    """Raises ``ValueError`` when the file is not JSON."""
    return verify_text(text, KeyRing.from_wire(keys))
