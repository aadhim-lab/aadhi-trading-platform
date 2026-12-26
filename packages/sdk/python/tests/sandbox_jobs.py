"""What the workers of ``test_sandbox.py`` are asked to do. Loaded by the starter, so it
imports nothing of the tests."""

from __future__ import annotations

import ctypes
import json
import mmap
import os
import socket
import subprocess
import threading
import time
from collections.abc import Callable


def _file(arg: str) -> str:
    with open(arg, encoding="utf-8") as file:
        return file.read()[:20]


def _write(arg: str) -> str:
    descriptor = os.open(arg, os.O_CREAT | os.O_WRONLY)
    os.close(descriptor)
    return "written"


def _connect(arg: str) -> str:
    with socket.socket(socket.AF_INET) as outside:
        outside.connect(("127.0.0.1", int(arg)))
        return "connected"


def _unix(_: str) -> str:
    with socket.socket(socket.AF_UNIX):
        return "made"


def _pair(_: str) -> str:
    a, b = socket.socketpair()
    a.close()
    b.close()
    return "made"


def _start(_: str) -> str:
    return subprocess.run(["/bin/true"], check=True).args[0]


def _fork(_: str) -> str:
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)
    return "forked"


def _thread(_: str) -> str:
    thread = threading.Thread(target=time.sleep, args=(0,))
    thread.start()
    thread.join()
    return "started"


def _new_code(_: str) -> str:
    with mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC):
        return "mapped"


def _signal(arg: str) -> str:
    os.kill(int(arg), 0)
    return "sent"


def _folder(_: str) -> str:
    return str(len(os.listdir("/")))


ATTEMPTS: dict[str, Callable[[str], str]] = {
    "read a file": _file,
    "write a file": _write,
    "list a folder": _folder,
    "connect": _connect,
    "make a socket": _unix,
    "make a pair of sockets": _pair,
    "start a program": _start,
    "make a process": _fork,
    "start a thread": _thread,
    "make new code runnable": _new_code,
    "signal a process": _signal,
}


def attempt(job: bytes) -> bytes:
    name, arg = json.loads(job)
    try:
        return json.dumps(["done", ATTEMPTS[name](arg)]).encode()
    except (OSError, RuntimeError) as error:
        return json.dumps(["refused", type(error).__name__]).encode()


def surroundings(_: bytes) -> bytes:
    """What a worker still holds: its variables, and the files and connections open to it."""
    held = []
    for number in range(256):
        try:
            os.fstat(number)
        except OSError:
            continue
        held.append(number)
    return json.dumps({"variables": dict(os.environ), "open": held}).encode()


_seen: list[str] = []


def remember(job: bytes) -> bytes:
    """What a worker still knows of the jobs before."""
    _seen.append(job.decode())
    return json.dumps(_seen).encode()


def sums(job: bytes) -> bytes:
    count = int(job)
    return str(sum(range(count))).encode()


def echo(job: bytes) -> bytes:
    return job


def misbehave(job: bytes) -> bytes:
    match job:
        case b"spin":
            while True:
                pass
        case b"grow":
            return bytes(len([bytearray(1024 * 1024) for _ in range(4096)]))
        case b"large":
            return bytes(3 * 1024 * 1024)
        case b"raise":
            raise ValueError("not a calculation")
        case b"crash":
            ctypes.string_at(0)
    return b"well"
