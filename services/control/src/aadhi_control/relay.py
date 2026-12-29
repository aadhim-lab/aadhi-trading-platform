"""The one way out: ``python -m aadhi_control.relay`` (ADR 0065, ADR 0083).

The control service holds the keys of the platform and has no route to the internet. This small
program has a route and holds nothing. It opens a connection to an identity provider on its list,
on port 443, or to the one mail server that is set, on port 465, and passes bytes on. The
encryption is between the control service and the provider, so nothing can be read here. By default
the list is empty and there is no mail server, and nothing passes.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
import socket
from collections import Counter

log = logging.getLogger("aadhi.control.relay")

MAX_CONNECTIONS = 50
MAX_PER_HOST = 10  # a provider that hangs must not use up the places of the others
IDLE_SECONDS = 30.0
_REFUSED = b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
_FAILED = b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"


def hosts_from_env() -> frozenset[str]:
    """Names separated by commas. No wildcard: each provider is a decision."""
    listed = os.environ.get("AADHI_SIGN_IN_HOSTS", "").lower().split(",")
    return frozenset(name.strip() for name in listed if name.strip())


def mail_host_from_env() -> str | None:
    """The one mail server that customers' alerts leave through."""
    return os.environ.get("AADHI_SMTP_HOST", "").strip().lower() or None


async def public_address(host: str) -> str | None:
    """An address of the host on the internet. A name that leads into this machine or a private
    network is refused, whoever controls the name."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return None
    addresses = [str(entry[4][0]) for entry in found]
    if not addresses or not all(ipaddress.ip_address(a).is_global for a in addresses):
        return None
    return addresses[0]


class Relay:
    def __init__(self, hosts: frozenset[str], mail_host: str | None = None) -> None:
        self._allowed = {(host, "443") for host in hosts}
        if mail_host:
            self._allowed.add((mail_host, "465"))
        self._open = 0
        self._to: Counter[str] = Counter()

    def _wanted(self, request: bytes) -> tuple[str, int] | None:
        """The host and port of ``CONNECT host:port``, if the pair is allowed."""
        words = request.split(b"\r\n", 1)[0].decode("ascii", "replace").split(" ")
        if len(words) != 3 or words[0] != "CONNECT":
            return None
        host, _, port = words[1].lower().rpartition(":")
        return (host, int(port)) if (host, port) in self._allowed else None

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._open += 1
        counted: str | None = None
        try:
            if self._open > MAX_CONNECTIONS:
                writer.write(_FAILED)
                return
            async with asyncio.timeout(10):
                wanted = self._wanted(await reader.readuntil(b"\r\n\r\n"))
                address = await public_address(wanted[0]) if wanted else None
                if wanted is None or address is None:
                    log.warning("refused a connection that is not on the list")
                    writer.write(_REFUSED)
                    return
                host, port = wanted
                if self._to[host] >= MAX_PER_HOST:
                    writer.write(_FAILED)
                    return
                counted = host
                self._to[host] += 1
                try:
                    far_reader, far_writer = await asyncio.open_connection(address, port)
                except OSError:
                    writer.write(_FAILED)
                    return
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            try:
                await asyncio.gather(_pass(reader, far_writer), _pass(far_reader, writer))
            finally:
                far_writer.close()
        except (TimeoutError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            self._open -= 1
            if counted:
                self._to[counted] -= 1
            with contextlib.suppress(OSError):
                await writer.drain()
            writer.close()


async def _pass(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await asyncio.wait_for(reader.read(65536), IDLE_SECONDS):
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    hosts = hosts_from_env()
    mail_host = mail_host_from_env()
    server = await asyncio.start_server(Relay(hosts, mail_host).serve, "0.0.0.0", 8000)  # noqa: S104
    log.info("identity providers on the list: %d; mail server: %s", len(hosts), bool(mail_host))
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
