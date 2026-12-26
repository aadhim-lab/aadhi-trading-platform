"""The phone app as people use it: the real Flutter app against the real services of the
``platform`` fixture, on a screen of a phone's size. ``apps/mobile/live_test/robot.dart``
taps, types and reads as it is told over a local connection. Only the phone's own parts are
stand-ins: key store, fingerprint reader, file picker and share sheet.

With ``AADHI_PHONE_DEVICE`` the same app is installed on that emulator or phone and used there,
with the phone's own key store. The pipeline does this for the journeys of AT-02.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import signal
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlsplit

from ._platform import PASSWORD, Caller, Platform

__all__ = [
    "Installation",
    "Line",
    "Phone",
    "adb",
    "device",
    "flutter",
    "installation",
    "line",
    "phone",
]

APP = Path(__file__).resolve().parents[2] / "apps" / "mobile"
APP_ID = (
    json.loads((APP.parents[1] / "packages/brand/brand.json").read_text())["app_identifiers"][
        "android"
    ]
    or "com.example.aadhi_mobile"
)
START_SECONDS = 900  # the first start compiles the app, and on a device builds and installs it
ANSWER_SECONDS = 150  # longer than the app itself waits for a screen (live_test/robot.dart)


def flutter() -> str | None:
    return os.environ.get("AADHI_FLUTTER") or shutil.which("flutter")


def device() -> str | None:
    """The emulator or phone to use, by its adb name. Without one the app runs on this machine."""
    return os.environ.get("AADHI_PHONE_DEVICE")


class Phone:
    """Every action waits until the screen is ready, and returns the texts now on it."""

    def __init__(
        self, platform: Platform, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._platform, self._reader, self._writer = platform, reader, writer

    async def _ask(self, do: str, name: str = "", value: str = "") -> Any:
        self._writer.write(json.dumps({"do": do, "name": name, "value": value}).encode() + b"\n")
        await self._writer.drain()
        line = await asyncio.wait_for(self._reader.readline(), ANSWER_SECONDS)
        assert line, "the app stopped"
        answer = json.loads(line)
        assert "error" not in answer, f"{do} {name!r}: {answer['error']}"
        return answer["ok"]

    async def start(self, api: str) -> None:
        """Opens the app against the services at this address."""
        await self._ask("start", api)

    async def tap(self, name: str, *, under: str = "") -> list[str]:
        """Touch what carries this text, or this name for a screen reader. ``under`` names a
        text above it, for a button that a list repeats."""
        return list(await self._ask("tap", name, under))

    async def touch(self, name: str, across: float) -> list[str]:
        """Touch a picture such as a chart, at this share of its width."""
        return list(await self._ask("touch", name, str(across)))

    async def enter(self, field: str, value: str) -> list[str]:
        return list(await self._ask("enter", field, value))

    async def section(self, name: str) -> list[str]:
        """Open a part of the app from the bar at the bottom, or from the list under More.
        Pages opened before are left first."""
        return list(await self._ask("section", name))

    async def wait(self, text: str) -> list[str]:
        return list(await self._ask("wait", text))

    async def reach(self, text: str) -> list[str]:
        """Scroll until this text is on the screen."""
        return list(await self._ask("reach", text))

    async def back(self) -> list[str]:
        return list(await self._ask("back"))

    async def texts(self) -> list[str]:
        return list(await self._ask("texts"))

    async def choose_file(self, name: str, content: bytes) -> None:
        """The file the person picks the next time the app asks for one."""
        await self._ask("choose_file", name, base64.b64encode(content).decode())

    async def shared(self) -> list[tuple[str, bytes]]:
        """The files the app handed to the phone's share sheet."""
        return [(f["name"], base64.b64decode(f["bytes"])) for f in await self._ask("shared")]

    async def sign_in(self, person: Caller) -> list[str]:
        await self.enter("Email", person.email)
        await self.enter("Password", PASSWORD)
        await self.tap("Sign in")
        await self.enter("6-digit code", self._platform.code(person.totp_secret))
        await self.tap("Continue")
        return await self.wait("Home")

    async def end(self) -> None:
        self._writer.write(b'{"do": "end"}\n')
        await self._writer.drain()


async def adb(*command: str, refused: bool = False) -> bytes:
    """A command to the emulator or phone that AADHI_PHONE_DEVICE names, and what it said.
    With ``refused`` the command must fail."""
    sdk = os.environ.get("ANDROID_HOME", "")
    found = shutil.which("adb") or f"{sdk}/platform-tools/adb"
    process = await asyncio.create_subprocess_exec(
        found, "-s", str(device()), *command,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )  # fmt: skip
    said, wrong = await process.communicate()
    everything = (said + wrong).decode(errors="replace")[-3000:]
    assert (process.returncode != 0) is refused, f"adb {command}: {everything}"
    return said + wrong if refused else said


@asynccontextmanager
async def _listening(platform: Platform) -> AsyncIterator[tuple[asyncio.Future[Phone], int]]:
    """Waits for the app to connect, on a port of this machine."""
    connected: asyncio.Future[Phone] = asyncio.get_running_loop().create_future()

    async def arrived(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connected.set_result(Phone(platform, reader, writer))

    server = await asyncio.start_server(arrived, "127.0.0.1", 0, limit=2**24)
    try:
        yield connected, server.sockets[0].getsockname()[1]
    finally:
        server.close()


async def _connect_device(api: str, port: int) -> str:
    """Two ports of the phone lead to this machine (integration_test/robot_test.dart). Returns
    the address of the services as the phone sees it."""
    await adb("reverse", "tcp:18080", f"tcp:{urlsplit(api).port}")
    await adb("reverse", "tcp:18081", f"tcp:{port}")
    return f"{urlsplit(api).scheme}://127.0.0.1:18080"


@asynccontextmanager
async def _flutter_test(
    platform: Platform, api: str, store: Path | None = None
) -> AsyncIterator[tuple[Phone, asyncio.subprocess.Process, asyncio.Task[tuple[bytes, bytes]]]]:
    found = flutter()
    assert found, "these tests need Flutter; name it in AADHI_FLUTTER"
    async with _listening(platform) as (connected, port):
        start = ["live_test/robot_test.dart"]
        if on := device():
            api = await _connect_device(api, port)
            start = ["-d", on, "integration_test/robot_test.dart"]
        kept = {"ROBOT_STORE": str(store)} if store else {}
        process = await asyncio.create_subprocess_exec(
            found, "test", "--no-pub", "--reporter", "expanded", *start,
            cwd=APP, env={**os.environ, "ROBOT_PORT": str(port), **kept},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )  # fmt: skip
        output = asyncio.create_task(process.communicate())
        try:
            await asyncio.wait(
                {connected, output}, timeout=START_SECONDS, return_when="FIRST_COMPLETED"
            )
            if not connected.done():
                said = output.result()[0].decode() if output.done() else "nothing in time"
                raise AssertionError(f"the phone app did not start:\n{said[-9000:]}")
            app = connected.result()
            await app.start(api)
            yield app, process, output
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL if store else signal.SIGTERM)
            await asyncio.gather(output, return_exceptions=True)


@asynccontextmanager
async def phone(platform: Platform, api: str) -> AsyncIterator[Phone]:
    """The app, freshly installed: nobody is signed in."""
    async with _flutter_test(platform, api) as (app, process, output):
        yield app
        await app.end()
        said = (await asyncio.wait_for(asyncio.shield(output), 60))[0].decode()
        assert process.returncode == 0, f"the phone app reported a fault:\n{said[-9000:]}"


class Installation:
    """The app on one phone, opened and killed several times. On an emulator it is installed as
    a person's phone installs it, and what it stored stays, in the phone's own key store. On
    this machine a file stands in for the key store, and there is nothing to install."""

    _built: ClassVar[dict[int, Path]] = {}

    def __init__(self, platform: Platform, api: str, folder: Path) -> None:
        self._platform, self._api, self.folder = platform, api, folder

    async def package(self, build: int) -> Path:
        """The app as build number ``build``, made once for a run."""
        if build not in self._built:
            process = await asyncio.create_subprocess_exec(
                str(flutter()), "build", "apk", "--debug", "--no-pub",
                "--target-platform", "android-x64", "--target", "integration_test/robot_test.dart",
                "--build-number", str(build),
                cwd=APP, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )  # fmt: skip
            said, _ = await asyncio.wait_for(process.communicate(), START_SECONDS)
            assert process.returncode == 0, said.decode()[-9000:]
            kept = Path(tempfile.mkdtemp(prefix="aadhi-phone-")) / f"build-{build}.apk"
            shutil.copy(APP / "build/app/outputs/flutter-apk/app-debug.apk", kept)
            self._built[build] = kept
        return self._built[build]

    async def install(self, build: int) -> None:
        """Installs this build over the one that is there."""
        if device():
            await adb("install", "--no-incremental", "-r", str(await self.package(build)))
            seen = (await adb("shell", "dumpsys", "package", APP_ID)).decode()
            assert f"versionCode={build} " in seen, seen[:2000]

    @asynccontextmanager
    async def opened(self, api: str | None = None) -> AsyncIterator[Phone]:
        """The app from its start until it is killed without warning, as Android does when it
        needs the memory."""
        api = api or self._api
        if not device():
            async with _flutter_test(self._platform, api, self.folder / "kept.json") as (app, *_):
                yield app
            return
        async with _listening(self._platform) as (connected, port):
            seen_as = await _connect_device(api, port)
            await adb(
                "shell",
                "am",
                "start",
                "-W",
                "-n",
                f"{APP_ID}/com.example.aadhi_mobile.MainActivity",
            )
            try:
                app = await asyncio.wait_for(connected, 90)
                await app.start(seen_as)
                yield app
            finally:
                await adb("shell", "am", "force-stop", APP_ID)


@asynccontextmanager
async def installation(platform: Platform, api: str, folder: Path) -> AsyncIterator[Installation]:
    """The first build, installed on a phone that never had the app."""
    if device():
        with suppress(AssertionError):  # it was not there
            await adb("uninstall", APP_ID)
    app = Installation(platform, api, folder)
    await app.install(1)
    try:
        yield app
    finally:
        if device():
            await adb("uninstall", APP_ID)


class Line:
    """The connection between the phone and the services, in the hands of a test."""

    def __init__(self, target: int) -> None:
        self._target = target
        self._server: asyncio.Server | None = None
        self._open: set[asyncio.StreamWriter] = set()
        self._copies: set[asyncio.Task[None]] = set()
        self.port = 0
        self.asked = bytearray()
        """Everything the phone sent."""
        self.answers = bytearray()
        """Everything the services answered."""
        self.lose_answers = False
        """The services still get every request, and the phone gets no answer."""

    async def restore(self) -> None:
        self._server = await asyncio.start_server(self._joined, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def cut(self) -> None:
        """No connection from now on, and those that are open break."""
        assert self._server
        self._server.close()
        for writer in list(self._open):
            writer.transport.abort()
        await asyncio.gather(*self._copies, return_exceptions=True)

    async def _joined(
        self, phone_in: asyncio.StreamReader, phone_out: asyncio.StreamWriter
    ) -> None:
        try:
            there_in, there_out = await asyncio.open_connection("127.0.0.1", self._target)
        except OSError:
            phone_out.transport.abort()
            return
        ends = {phone_out, there_out}
        self._open |= ends

        async def copy(
            source: asyncio.StreamReader, to: asyncio.StreamWriter, *, answer: bool
        ) -> None:
            with suppress(OSError):
                while data := await source.read(65536):
                    kept = self.answers if answer else self.asked
                    kept += data
                    if answer and self.lose_answers:
                        break
                    to.write(data)
                    await to.drain()
            for writer in ends:
                writer.transport.abort()
            self._open.difference_update(ends)

        for source, to, answer in ((phone_in, there_out, False), (there_in, phone_out, True)):
            task = asyncio.create_task(copy(source, to, answer=answer))
            self._copies.add(task)
            task.add_done_callback(self._copies.discard)


@asynccontextmanager
async def line(api: str) -> AsyncIterator[Line]:
    opened = Line(int(urlsplit(api).port or 0))
    await opened.restore()
    try:
        yield opened
    finally:
        await opened.cut()
