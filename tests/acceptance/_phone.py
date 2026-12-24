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
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ._platform import PASSWORD, Caller, Platform

__all__ = ["Phone", "device", "flutter", "phone"]

APP = Path(__file__).resolve().parents[2] / "apps" / "mobile"
START_SECONDS = 900  # the first start compiles the app, and on a device builds and installs it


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
        line = await asyncio.wait_for(self._reader.readline(), 60)
        assert line, "the app stopped"
        answer = json.loads(line)
        assert "error" not in answer, f"{do} {name!r}: {answer['error']}"
        return answer["ok"]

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


async def _adb(*command: str) -> None:
    """A command to the emulator or phone that AADHI_PHONE_DEVICE names."""
    sdk = os.environ.get("ANDROID_HOME", "")
    found = shutil.which("adb") or f"{sdk}/platform-tools/adb"
    process = await asyncio.create_subprocess_exec(
        found, "-s", str(device()), *command,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )  # fmt: skip
    said, _ = await process.communicate()
    assert process.returncode == 0, f"adb {command}: {said.decode()}"


@asynccontextmanager
async def phone(platform: Platform, api: str) -> AsyncIterator[Phone]:
    """The app, freshly installed: nobody is signed in."""
    found = flutter()
    assert found, "these tests need Flutter; name it in AADHI_FLUTTER"
    connected: asyncio.Future[Phone] = asyncio.get_running_loop().create_future()

    async def arrived(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connected.set_result(Phone(platform, reader, writer))

    server = await asyncio.start_server(arrived, "127.0.0.1", 0, limit=2**24)
    port = server.sockets[0].getsockname()[1]
    start = ["live_test/robot_test.dart"]
    if on := device():
        # Two ports of the phone lead to this machine (integration_test/robot_test.dart).
        await _adb("reverse", "tcp:18080", f"tcp:{urlsplit(api).port}")
        await _adb("reverse", "tcp:18081", f"tcp:{port}")
        start = ["-d", on, "integration_test/robot_test.dart"]
    process = await asyncio.create_subprocess_exec(
        found, "test", "--no-pub", "--reporter", "expanded", *start,
        cwd=APP, env={**os.environ, "ROBOT_API": api, "ROBOT_PORT": str(port)},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True,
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
        yield app
        await app.end()
        said = (await asyncio.wait_for(asyncio.shield(output), 60))[0].decode()
        assert process.returncode == 0, f"the phone app reported a fault:\n{said[-9000:]}"
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
        await asyncio.gather(output, return_exceptions=True)
        server.close()
