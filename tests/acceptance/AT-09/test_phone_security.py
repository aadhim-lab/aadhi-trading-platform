"""AT-09, the phone app against the OWASP mobile list: what it leaves on the phone, whom it
talks to, and altered copies of it. The pipeline runs these on an emulator with the installed
app and the phone's own key store (``_phone.py``). An independent test of the app
(V3-15.04) is still needed: these checks do not replace it.
"""

from __future__ import annotations

import asyncio
import base64
import io
import os
import re
import shutil
import ssl
import subprocess
import tarfile
import zipfile
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .. import _phone
from .._platform import PASSWORD

pytestmark = [pytest.mark.at("AT-09"), pytest.mark.scenario("AT-09.03")]
ANDROID = "{http://schemas.android.com/apk/res/android}"


def tool(name: str) -> str:
    """The newest of the Android build tools."""
    found = sorted((Path(os.environ["ANDROID_HOME"]) / "build-tools").glob(f"*/{name}"))
    return str(found[-1])


def shapes(secret: str) -> list[bytes]:
    """The ways in which a program would write a text to a file without protecting it."""
    raw = secret.encode()
    return [raw, secret.encode("utf-16-le"), base64.b64encode(raw).rstrip(b"=")[:-1]]


async def everything_on_the_phone() -> dict[str, bytes]:
    """The app's private files, the shared storage and the system log."""
    private = await _phone.adb("exec-out", "run-as", _phone.APP_ID, "tar", "-cf", "-", ".")
    found: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(private)) as files:
        for entry in files:
            if entry.isfile():
                found[entry.name] = files.extractfile(entry).read()  # type: ignore[union-attr]
    found["shared storage"] = await _phone.adb("exec-out", "tar", "-cf", "-", "/sdcard/")
    found["system log"] = await _phone.adb("logcat", "-d", "-b", "all")
    return found


@pytest.mark.req("V3-04.13")
async def test_the_phone_keeps_no_readable_secret_and_forgets_the_session_at_sign_out(
    installed_phone: Any, phone_line: Any, on_a_device: Any, organisation: Any
) -> None:
    """While somebody is signed in, neither the app's own files, nor the shared storage, nor the system log hold the password, the authenticator secret or a session token in readable form, although the app is still signed in after a restart. After signing out it starts at the sign-in screen."""
    who = organisation.manager
    await _phone.adb("logcat", "-c")
    async with installed_phone.opened() as phone:
        await phone.sign_in(who)
        await phone.section("Portfolio")
        await phone.reach("Equity")
        answers = bytes(phone_line.answers).decode(errors="replace")
        tokens = set(re.findall(r'"(?:access|refresh)_token":\s*"([^"]{20,})"', answers))
        assert len(tokens) >= 2, "the test saw no tokens"
        found = await everything_on_the_phone()
    store = [name for name in found if "SecureStorage" in name]
    assert store, sorted(found)
    for secret in {PASSWORD, who.totp_secret, *tokens}:
        for shape in shapes(secret):
            where = [name for name, content in found.items() if shape in content]
            assert not where, f"a secret that starts with {secret[:6]} is readable in {where}"

    async with installed_phone.opened() as phone:
        await phone.wait("Home")
        await phone.section("Settings")
        await phone.tap("Sign out")
    async with installed_phone.opened() as phone:
        seen = await phone.wait("Sign in")
        assert "Portfolio" not in seen, seen


def certificate(folder: Path) -> ssl.SSLContext:
    """A server that says it is this address, and that nobody vouches for."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(UTC)
    signed = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]), critical=False
        )
        .sign(key, hashes.SHA256())
    )  # fmt: skip
    pem = folder / "server.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + signed.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(pem)
    return context


@pytest.mark.req("V3-04.13")
async def test_the_app_tells_nothing_to_a_server_whose_certificate_it_cannot_trust(
    installed_phone: Any, organisation: Any, tmp_path: Path
) -> None:
    """Somebody between the phone and the server answers with a certificate of their own for the right address. The app ends the connection before it says anything, shows that it cannot reach the server, and offers no way to go on."""
    told: list[bytes] = []

    async def between(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        told.append(await reader.read(65536))
        writer.close()

    server = await asyncio.start_server(between, "127.0.0.1", 0, ssl=certificate(tmp_path))
    port = server.sockets[0].getsockname()[1]
    async with server, _phone.line(f"https://127.0.0.1:{port}") as line:
        async with installed_phone.opened(f"https://127.0.0.1:{line.port}") as phone:
            await phone.enter("Email", organisation.manager.email)
            await phone.enter("Password", PASSWORD)
            await phone.tap("Sign in")
            seen = await phone.reach("Cannot reach the server")
        assert "6-digit code" not in seen, seen
        assert line.asked[:2] == b"\x16\x03", "the app did not try a protected connection"
        assert not any(told), "the app spoke to a server it cannot trust"


async def refused(package: Path) -> str:
    said = await _phone.adb("install", "--no-incremental", "-r", str(package), refused=True)
    return said.decode(errors="replace")


@pytest.mark.req("V3-04.13")
async def test_an_altered_copy_of_the_app_is_refused_and_cannot_take_over_its_data(
    installed_phone: Any, on_a_device: Any, organisation: Any, tmp_path: Path
) -> None:
    """A copy of the app with one changed byte is not installed. The same app signed by somebody else is not installed over it either, so it never reads what the app stored. The app in use stays as it was, with the person signed in."""
    async with installed_phone.opened() as phone:
        await phone.sign_in(organisation.manager)
    original = await installed_phone.package(2)

    altered = tmp_path / "altered.apk"
    content = bytearray(original.read_bytes())
    with zipfile.ZipFile(original) as files:
        largest = max(files.infolist(), key=lambda entry: entry.compress_size)
    content[largest.header_offset + 1000 + largest.compress_size // 2] ^= 1
    altered.write_bytes(content)
    said = await refused(altered)
    assert re.search(r"INSTALL_(PARSE_)?FAILED", said), said

    keys, foreign = tmp_path / "somebody.jks", tmp_path / "foreign.apk"
    keytool = shutil.which("keytool")
    assert keytool, "this test needs Java"
    for command in (
        [keytool, "-genkeypair", "-keystore", str(keys), "-storepass", "somebody", "-alias", "x",
         "-keyalg", "RSA", "-keysize", "2048", "-validity", "2", "-dname", "CN=somebody"],
        [tool("apksigner"), "sign", "--ks", str(keys), "--ks-pass", "pass:somebody",
         "--out", str(foreign), str(original)],
    ):  # fmt: skip
        await asyncio.to_thread(subprocess.run, command, check=True, capture_output=True)
    said = await refused(foreign)
    assert "INSTALL_FAILED_UPDATE_INCOMPATIBLE" in said, said

    async with installed_phone.opened() as phone:
        await phone.wait("Home")


@pytest.mark.req("V3-04.13")
async def test_the_release_build_is_closed_to_debuggers_backups_and_other_apps(
    installed_phone: Any, on_a_device: Any
) -> None:
    """The settings of the Android release build, with those of every package in it: no debugger, no backup of its data, no unprotected connection, no permission beyond the network and the screen lock, and nothing but its start screen that another app may open."""
    built = await asyncio.create_subprocess_exec(
        "./gradlew", "--quiet", ":app:processReleaseMainManifest",
        cwd=_phone.APP / "android",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )  # fmt: skip
    said, _ = await asyncio.wait_for(built.communicate(), _phone.START_SECONDS)
    assert built.returncode == 0, said.decode()[-3000:]
    made = _phone.APP / "build/app/intermediates"
    settings = sorted(made.glob("merged_manifest*/release/**/AndroidManifest.xml"))
    assert settings, sorted(str(p) for p in made.glob("*manifest*/*"))
    manifest = ElementTree.parse(settings[0]).getroot()
    [app] = manifest.findall("application")
    assert app.get(f"{ANDROID}debuggable") in (None, "false")
    assert app.get(f"{ANDROID}allowBackup") == "false"
    assert app.get(f"{ANDROID}usesCleartextTraffic") == "false"

    asked = {str(p.get(f"{ANDROID}name")) for p in manifest.iter("uses-permission")}
    own = f"{_phone.APP_ID}.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION"
    allowed = {"INTERNET", "USE_BIOMETRIC", "USE_FINGERPRINT"}
    assert asked <= {f"android.permission.{name}" for name in allowed} | {own}, asked

    open_to_others = {
        str(part.get(f"{ANDROID}name"))
        for part in app
        if part.get(f"{ANDROID}exported") == "true" and not part.get(f"{ANDROID}permission")
    }
    assert open_to_others == {"com.example.aadhi_mobile.MainActivity"}, open_to_others
