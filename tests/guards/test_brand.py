"""Guard: brand in one place (execution plan rule 9)."""

from __future__ import annotations

import json
import re

from aadhi_contracts import models

from ._files import REPO, read, rel, source_files

BRAND = REPO / "packages" / "brand"


def test_brand_file_is_complete_and_matches_the_api_schema() -> None:
    data = json.loads(read(BRAND / "brand.json"))
    brand = models.Brand.model_validate(
        {k: v for k, v in data.items() if k in models.Brand.model_fields and v is not None}
    )
    assert brand.domain == "quant.aadhi.io"
    for key in ["primary", "ink", "surface", "positive", "negative", "simulated"]:
        assert re.fullmatch(r"#[0-9A-Fa-f]{6}", data["colors"][key]), key
    for name, path in data["logos"].items():
        assert (BRAND / path).is_file(), f"logo {name} points at a missing file"
    assert "simulated" in data["legal_notice"].lower()
    assert data["app_identifiers"]["android"] is None and data["app_identifiers"]["ios"] is None


def test_code_does_not_hard_code_the_product_name() -> None:
    """Code reads the name from brand.json. Docstrings and comments may mention it."""
    pattern = re.compile(r"""["'`]AADHI Quant AI["'`]""")
    allowed = ("packages/brand/", "packages/contracts/", "docs/")
    offenders = [
        rel(p) for p in source_files()
        if not rel(p).startswith(allowed) and "/tests/" not in rel(p) and pattern.search(read(p))
    ]  # fmt: skip
    assert not offenders, f"read the name from packages/brand/brand.json instead: {offenders}"
