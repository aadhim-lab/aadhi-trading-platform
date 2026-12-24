"""The register of everything other people wrote that this product uses (V3-15.11).

    python tools/licences.py write    rebuild docs/licences/dependencies.csv
    python tools/licences.py check    compare it with the lock files and the policy

``write`` needs the Python, JavaScript and Flutter packages installed, because the licence is
read from each package. ``check`` reads only files of the repository. It fails when a package
in a lock file, or a container image, is not in the register with that version, when the
register names one that is gone, and when a licence is neither in ``ALLOWED`` nor accepted by
name in ``REVIEWED`` with the reason. This is a record for a lawyer to review, not legal advice.
"""

from __future__ import annotations

import csv
import importlib.metadata
import json
import re
import subprocess
import sys
import tomllib
import urllib.request
from collections.abc import Iterator
from dataclasses import astuple, dataclass, fields
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[1]
REGISTER = REPO / "docs/licences/dependencies.csv"

# Licences that ask for the notice to be kept and little else.
ALLOWED = {
    "0BSD", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "BlueOak-1.0.0", "CC0-1.0", "ISC",
    "MIT", "MIT-0", "OFL-1.1", "PostgreSQL", "PSF-2.0", "Python-2.0", "Unlicense", "Zlib",
}  # fmt: skip
WEAK = "Used unmodified as a separate library. A change to it would have to be published."
SERVER = "Runs unmodified as a separate program on our server. No copy is given to anyone."
OWN_USE = (
    "Source-available, not open source. It allows our use, as a part inside our own service. It "
    "does not allow offering the program itself to others as a service, which we do not do."
)
# Accepted one by one: the start of the package's name, its licence, and why.
REVIEWED: dict[tuple[str, str], str] = {
    ("psycopg", "LGPL-3.0-only"): WEAK,
    ("@img/sharp", "LGPL-3.0-or-later"): WEAK,
    ("@img/sharp", "Apache-2.0 AND LGPL-3.0-or-later"): WEAK,
    ("@img/sharp", "Apache-2.0 AND LGPL-3.0-or-later AND MIT"): WEAK,
    ("lightningcss", "MPL-2.0"): "Only builds the style sheets. " + WEAK,
    ("axe-core", "MPL-2.0"): "Only tests the screens. " + WEAK,
    ("hypothesis", "MPL-2.0"): "Only tests. " + WEAK,
    ("pathspec", "MPL-2.0"): "Only checks the code. " + WEAK,
    ("certifi", "MPL-2.0"): WEAK,
    ("caniuse-lite", "CC-BY-4.0"): "Data about browsers, read while building. Named here as its source.",
    ("url-template", "BSD"): "Only used while generating code. Its text is the three-clause BSD licence.",
    ("timescale/timescaledb", "Timescale License"): OWN_USE,
    ("redis", "RSALv2 OR SSPL-1.0"): OWN_USE,
    ("redpandadata/redpanda", "BUSL-1.1"): OWN_USE,
    ("node", "MIT and others"): SERVER,
    ("python", "PSF-2.0 and others"): SERVER,
}  # fmt: skip

# The licence of the main program in each image. The Linux packages beneath it have their own.
IMAGES = {
    "caddy": "Apache-2.0",
    "node": "MIT and others",
    "prom/alertmanager": "Apache-2.0",
    "prom/blackbox-exporter": "Apache-2.0",
    "prom/node-exporter": "Apache-2.0",
    "prom/prometheus": "Apache-2.0",
    "prometheuscommunity/postgres-exporter": "Apache-2.0",
    "python": "PSF-2.0 and others",
    "redis": "RSALv2 OR SSPL-1.0",
    "redpandadata/redpanda": "BUSL-1.1",
    "timescale/timescaledb": "Timescale License",
}


@dataclass(frozen=True, order=True)
class Entry:
    ecosystem: str
    name: str
    version: str
    licence: str
    use: str
    """``product``: reaches the server or a person's device. ``development``: only builds
    and tests it."""


# What the repository uses -------------------------------------------------------------------


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def locked() -> set[tuple[str, str, str]]:
    """Every package of the three lock files that is not our own, and every container image."""
    found = set()
    for package in tomllib.loads((REPO / "uv.lock").read_text(encoding="utf-8"))["package"]:
        if "registry" in package["source"]:
            found.add(("python", _canonical(package["name"]), package["version"]))
    node = yaml.safe_load((REPO / "pnpm-lock.yaml").read_text(encoding="utf-8"))
    for key in node["packages"]:
        name, _, version = key.rpartition("@")
        found.add(("javascript", name, version))
    dart = yaml.safe_load((REPO / "apps/mobile/pubspec.lock").read_text(encoding="utf-8"))
    for name, package in dart["packages"].items():
        if package["source"] == "hosted":
            found.add(("dart", name, package["version"]))
    return found | {("image", name, "") for name in images()}


def images(compose: str = "*.yml") -> set[str]:
    """The container images our stack is built from or runs, without their tag."""
    text = "\n".join(
        path.read_text(encoding="utf-8")
        for folder, pattern in (("compose", compose), ("docker", "*.Dockerfile"))
        for path in sorted((REPO / "platform" / folder).glob(pattern))
    )
    named = re.findall(r"^\s*(?:image:|FROM)\s+(\S+)", text, re.M)
    named += re.findall(r"--from=(\S+[:@]\S+)", text)
    # Without a tag it is a stage of the same file; with a variable first it is our own image.
    return {re.split(r"[:@]", n)[0] for n in named if re.search(r"[:@]", n) and n[0] != "$"}


# Rebuilding the register --------------------------------------------------------------------

CLASSIFIERS = {
    "MIT License": "MIT", "Apache Software License": "Apache-2.0", "BSD License": "BSD-3-Clause",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0", "The Unlicense (Unlicense)": "Unlicense",
    "Python Software Foundation License": "PSF-2.0",
}  # fmt: skip


def _python() -> Iterator[Entry]:
    shipped = subprocess.run(
        ["uv", "export", "--all-packages", "--no-dev", "--no-hashes", "--no-emit-workspace", "-q"],
        cwd=REPO, check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    product = {_canonical(m) for m in re.findall(r"^([\w.-]+)", shipped, re.M)}
    installed = {_canonical(d.metadata["Name"]): d for d in importlib.metadata.distributions()}
    for _, name, version in sorted(k for k in locked() if k[0] == "python"):
        licence = "UNKNOWN"
        if name in installed:
            about = installed[name].metadata
            named = [
                CLASSIFIERS.get(c.split("::")[-1].strip(), c.split("::")[-1].strip())
                for c in about.get_all("Classifier") or []
                if c.startswith("License ::") and c.split("::")[-1].strip() != "OSI Approved"
            ]
            licence = (
                about.get("License-Expression")
                or " OR ".join(named)
                or (about.get("License") or "UNKNOWN").strip().splitlines()[0]
            )
        else:  # another operating system or Python version
            info = _fetch(f"https://pypi.org/pypi/{name}/{version}/json")["info"]
            named = [c.split("::")[-1].strip() for c in info["classifiers"] if "License ::" in c]
            licence = (
                info.get("license_expression")
                or " OR ".join(CLASSIFIERS.get(n, n) for n in named)
                or info.get("license")
                or "UNKNOWN"
            )
        yield Entry("python", name, version, licence, "product" if name in product else "development")  # fmt: skip


def _fetch(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=30) as answer:  # noqa: S310
        return json.load(answer)


def _node() -> Iterator[Entry]:
    def listed(*options: str) -> dict[tuple[str, str], str]:
        out = subprocess.run(
            ["pnpm", "licenses", "list", "--json", *options],
            cwd=REPO, check=True, capture_output=True, text=True,
        ).stdout  # fmt: skip
        return {
            (package["name"], version): licence
            for licence, packages in json.loads(out).items()
            for package in packages
            for version in package["versions"]
        }

    every, product = listed(), listed("--prod")
    shipped = {name for name, _ in product}
    for _, name, version in sorted(k for k in locked() if k[0] == "javascript"):
        licence = every.get((name, version))
        if licence is None:  # built for another operating system
            licence = _fetch(f"https://registry.npmjs.org/{name}/{version}").get("license")
        family = re.sub(r"-(darwin|linux|win32|linuxmusl|freebsd|android|wasm32|openharmony).*", "", name)  # fmt: skip
        used = (name, version) in product or any(n.startswith(family) and n != name for n in shipped if family != name)  # fmt: skip
        yield Entry("javascript", name, version, str(licence or "UNKNOWN").strip("()"),
                    "product" if used else "development")  # fmt: skip


TEXTS = (
    ("Apache License", "Apache-2.0"),
    ("Mozilla Public License", "MPL-2.0"),
    ("Permission is hereby granted, free of charge", "MIT"),
    ("GNU LESSER GENERAL PUBLIC", "LGPL"),
    ("GNU GENERAL PUBLIC", "GPL"),
)


def _dart() -> Iterator[Entry]:
    cache = Path.home() / ".pub-cache/hosted/pub.dev"
    dart = yaml.safe_load((REPO / "apps/mobile/pubspec.lock").read_text(encoding="utf-8"))
    for _, name, version in sorted(k for k in locked() if k[0] == "dart"):
        files = sorted((cache / f"{name}-{version}").glob("LICENSE*"))
        text = " ".join(files[0].read_text(encoding="utf-8").split()) if files else ""
        licence = next((spdx for words, spdx in TEXTS if words in text), "UNKNOWN")
        if "Redistribution and use in source and binary forms" in text:
            licence = "BSD-3-Clause" if "Neither the name" in text else "BSD-2-Clause"
        dev = dart["packages"][name]["dependency"] == "direct dev"
        yield Entry("dart", name, version, licence, "development" if dev else "product")


def write() -> None:
    entries = [*_python(), *_node(), *_dart()]
    on_server = images("*.server.yml")
    entries += [
        Entry(
            "image", n, "", IMAGES.get(n, "UNKNOWN"), "product" if n in on_server else "development"
        )
        for n in images()
    ]
    REGISTER.parent.mkdir(parents=True, exist_ok=True)
    with REGISTER.open("w", encoding="utf-8", newline="") as out:
        table = csv.writer(out, lineterminator="\n")
        table.writerow([f.name for f in fields(Entry)])
        table.writerows(astuple(e) for e in sorted(entries))


# Checking it --------------------------------------------------------------------------------


def register(path: Path = REGISTER) -> list[Entry]:
    with path.open(encoding="utf-8", newline="") as source:
        return [Entry(**row) for row in csv.DictReader(source)]


def permitted(entry: Entry) -> bool:
    """One of the choices of ``A OR B`` is enough; every part of ``A AND B`` is needed."""
    if any(entry.name.startswith(n) and entry.licence == licence for n, licence in REVIEWED):
        return True
    choices = re.split(r"\s+OR\s+", entry.licence)
    return any(
        all(part.strip("() ") in ALLOWED for part in re.split(r"\s+AND\s+", choice))
        for choice in choices
    )


def problems(entries: list[Entry], used: set[tuple[str, str, str]]) -> list[str]:
    known = {(e.ecosystem, e.name, e.version) for e in entries}
    found = [f"{' '.join(k).strip()} is used and not in the register" for k in sorted(used - known)]
    found += [f"{' '.join(k).strip()} is in the register and no longer used" for k in sorted(known - used)]  # fmt: skip
    found += [
        f"{e.ecosystem} {e.name}: {e.licence} is not a permitted licence and was not reviewed"
        for e in entries
        if not permitted(e)
    ]
    return found


def main() -> int:
    if sys.argv[1:] == ["write"]:
        write()
    elif sys.argv[1:] != ["check"]:
        sys.stderr.write(__doc__ or "")
        return 2
    found = problems(register(), locked())
    for line in found:
        sys.stdout.write(line + "\n")
    if found:
        sys.stdout.write("After a change of dependencies run `make licences` and review the new lines.\n")  # fmt: skip
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
