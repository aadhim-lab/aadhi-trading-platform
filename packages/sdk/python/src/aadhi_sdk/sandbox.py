"""Run one named function of ours in a process that can only calculate (Version 3.0 section 8.1).

A backtest reads a specification somebody wrote and prices from outside. It is worked out by
our own engine, and still it does not need the database, the network, a file or a password,
so it runs where there is none of them.

Three processes take part:

- **the service** calls ``Sandbox.run`` and gets the answer or a ``SandboxError``;
- **the starter** is a fresh interpreter with an empty environment. It loads the one function
  it was started for, holds no data, and makes a copy of itself for every job;
- **the worker** is that copy. Before it reads a byte of the job it gives up everything it
  will not need, and it ends with the job. The next job gets a new worker.

What a worker cannot do is enforced by Linux, not by our code:

- a system call filter allows calculating, memory and its one open channel. Everything else
  is refused: opening a file, a connection of any kind, starting a program or a process,
  memory that can hold new instructions, signals to other processes;
- processor time, memory and running time are limited, and so is the size of the answer;
- no privilege can be gained, and nothing is written when it is stopped.

It fails closed: without the filter there is no worker, and a job that ends in any other way
than with a complete answer is an error. The function is named in code by whoever builds the
``Sandbox``. A job is only ever data for it.
"""

from __future__ import annotations

import contextlib
import ctypes
import importlib
import os
import platform
import resource
import selectors
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

__all__ = ["Limits", "Sandbox", "SandboxError"]

type Work = Callable[[bytes], bytes]

_MB: Final = 1024 * 1024


class SandboxError(Exception):
    """A job did not finish. ``reason`` says why, in one of a few fixed words."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
        """``TIME``, ``MEMORY``, ``SIZE``, ``CRASHED`` or ``UNAVAILABLE``."""


@dataclass(frozen=True, slots=True)
class Limits:
    cpu_seconds: int = 60
    wall_seconds: int = 120
    memory_mb: int = 512
    """What a job may use on top of the loaded program."""
    answer_mb: int = 64


# -- what the worker gives up -----------------------------------------------------------------

_PR_SET_PDEATHSIG, _PR_SET_NO_NEW_PRIVS, _PR_SET_DUMPABLE, _PR_SET_SECCOMP = 1, 38, 4, 22
_ALLOW, _REFUSE, _KILL = 0x7FFF0000, 0x00050000 | 1, 0x80000000  # 1 is EPERM
_PROT_EXEC: Final = 4

# The system calls a worker may make, per processor type. mmap is allowed with a condition.
_CALLS: Final[dict[str, tuple[int, int, dict[str, int]]]] = {
    "x86_64": (0xC000003E, 9, {
        "read": 0, "write": 1, "close": 3, "fstat": 5, "lseek": 8, "munmap": 11, "brk": 12,
        "rt_sigaction": 13, "rt_sigprocmask": 14, "rt_sigreturn": 15, "mremap": 25,
        "madvise": 28, "getpid": 39, "exit": 60, "gettimeofday": 96, "sigaltstack": 131,
        "gettid": 186, "futex": 202, "clock_gettime": 228, "exit_group": 231,
        "getrandom": 318,
    }),
    "aarch64": (0xC00000B7, 222, {
        "read": 63, "write": 64, "close": 57, "fstat": 80, "lseek": 62, "munmap": 215,
        "brk": 214, "rt_sigaction": 134, "rt_sigprocmask": 135, "rt_sigreturn": 139,
        "mremap": 216, "madvise": 233, "getpid": 172, "exit": 93, "gettimeofday": 169,
        "sigaltstack": 132, "gettid": 178, "futex": 98, "clock_gettime": 113,
        "exit_group": 94, "getrandom": 278,
    }),
}  # fmt: skip


class _Filter(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_char_p)]


def _program() -> bytes:
    """The filter as the kernel reads it: a list of (code, if-true, if-false, value)."""
    arch, mmap, calls = _CALLS[platform.machine()]
    load, equal, any_bit, answer = 0x20, 0x15, 0x45, 0x06
    numbers = sorted(calls.values())
    steps = [
        (load, 0, 0, 4),  # the processor type of the call
        (equal, 1, 0, arch),
        (answer, 0, 0, _KILL),
        (load, 0, 0, 0),  # the number of the call
        (equal, 0, 4, mmap),
        (load, 0, 0, 16 + 2 * 8),  # mmap: what the new memory may be used for
        (any_bit, 0, 1, _PROT_EXEC),
        (answer, 0, 0, _REFUSE),
        (answer, 0, 0, _ALLOW),
    ]
    steps += [(equal, len(numbers) - i, 0, number) for i, number in enumerate(numbers)]
    steps += [(answer, 0, 0, _REFUSE), (answer, 0, 0, _ALLOW)]
    return b"".join(struct.pack("=HBBI", *step) for step in steps)


def _prctl(option: int, *values: int | ctypes.c_void_p) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    padded = [ctypes.c_ulong(v) if isinstance(v, int) else v for v in values]
    padded += [ctypes.c_ulong(0)] * (4 - len(padded))
    if libc.prctl(option, *padded) != 0:
        raise OSError(ctypes.get_errno(), f"prctl {option}")


def _confine(limits: Limits) -> None:
    """Give up everything but calculating. Raises when any part of it cannot be done."""
    with open("/proc/self/statm", encoding="ascii") as file:
        loaded = int(file.read().split()[0]) * os.sysconf("SC_PAGE_SIZE")
    os.nice(10)  # a test gives way to whoever is waiting for a page
    memory = loaded + limits.memory_mb * _MB
    for what, most in (
        (resource.RLIMIT_AS, memory),
        (resource.RLIMIT_CPU, limits.cpu_seconds),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_NPROC, 0),
        (resource.RLIMIT_NOFILE, 0),
    ):
        resource.setrlimit(what, (most, most))
    program = _program()
    rules = _Filter(len(program) // 8, program)
    _prctl(_PR_SET_DUMPABLE, 0)
    _prctl(_PR_SET_NO_NEW_PRIVS, 1)
    _prctl(_PR_SET_SECCOMP, 2, ctypes.cast(ctypes.byref(rules), ctypes.c_void_p))


# -- the worker and the starter -----------------------------------------------------------------

_DONE, _MEMORY, _CRASHED, _TIME, _SIZE = b"D", b"M", b"C", b"T", b"S"
_EXIT = {0: _DONE, 3: _MEMORY, 4: _SIZE}
_WORDS = {_MEMORY: "MEMORY", _TIME: "TIME", _SIZE: "SIZE", _CRASHED: "CRASHED"}


def _work(channel: int, work: Work, limits: Limits, starter: int) -> int:
    """One job, from giving everything up to the last byte of the answer."""
    _prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
    if os.getppid() != starter:
        return 1
    # The channel becomes number 3 and nothing else stays open.
    quiet = os.open(os.devnull, os.O_RDWR)
    for number in (0, 1, 2):
        os.dup2(quiet, number)
    if channel != 3:
        os.dup2(channel, 3)
    os.closerange(4, os.sysconf("SC_OPEN_MAX"))
    try:
        _confine(limits)
        job = bytearray()
        while piece := os.read(3, _MB):
            job += piece
        answer = memoryview(work(bytes(job)))
        if len(answer) > limits.answer_mb * _MB:
            return 4
        while answer:
            answer = answer[os.write(3, answer) :]
    except MemoryError:
        return 3
    return 0


def _start_workers(work: Work, limits: Limits) -> None:
    """Make a worker for every job that comes in, and say how each one ended."""
    control = socket.socket(fileno=0)
    waiting = selectors.DefaultSelector()
    waiting.register(control, selectors.EVENT_READ)
    # process handle -> (process, where to say how it ended, when it has to be done)
    running: dict[int, tuple[int, int, float]] = {}
    me = os.getpid()
    while True:
        now = time.monotonic()
        for handle, (_, _, latest) in running.items():
            if latest <= now:
                with contextlib.suppress(ProcessLookupError):
                    signal.pidfd_send_signal(handle, signal.SIGKILL)
        patience = min((max(0.05, end - now) for _, _, end in running.values()), default=None)
        for key, _ in waiting.select(patience):
            if key.fileobj is not control:
                pid, ended, _ = running.pop(key.fd)
                waiting.unregister(key.fd)
                os.close(key.fd)
                code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
                # Both limits on time end in a kill: this process's, and Linux's own.
                late = code in (-signal.SIGKILL, -signal.SIGXCPU)
                with contextlib.suppress(OSError):  # nobody waits for the answer any more
                    os.write(ended, _TIME if late else _EXIT.get(code, _CRASHED))
                os.close(ended)
                continue
            message, handles, _, _ = socket.recv_fds(control, 1, 2)
            if not message:
                return  # the service has ended; its workers end with this process
            channel, ended = handles
            pid = os.fork()
            if pid == 0:
                code = 1
                try:
                    code = _work(channel, work, limits, me)
                finally:
                    os._exit(code)
            os.close(channel)
            handle = os.pidfd_open(pid)
            running[handle] = (pid, ended, time.monotonic() + limits.wall_seconds)
            waiting.register(handle, selectors.EVENT_READ)


def main(arguments: list[str]) -> None:
    name, *numbers = arguments
    module, _, function = name.partition(":")
    work: Work = getattr(importlib.import_module(module), function)
    _start_workers(work, Limits(*map(int, numbers)))


# -- the service's side -------------------------------------------------------------------------


class Sandbox:
    """Runs ``work`` (``package.module:function``, taking and giving bytes), one new worker
    per job. ``run`` blocks, so call it from a worker thread. It may be called from several
    threads at once; how many run together is for the caller to limit."""

    def __init__(self, work: str, limits: Limits | None = None) -> None:
        self._work = work
        self._limits = limits or Limits()
        self._lock = threading.Lock()
        self._starter: subprocess.Popen[bytes] | None = None
        self._control: socket.socket | None = None

    def _hand_over(self, channel: socket.socket, ended: socket.socket) -> None:
        """Give a job's channels to the starter, which is started when there is none."""
        with self._lock:
            if self._starter is None or self._starter.poll() is not None:
                self._stop()
                self._start()
            assert self._control is not None
            socket.send_fds(self._control, [b"J"], [channel.fileno(), ended.fileno()])

    def command(self) -> list[str]:
        """How the starter is started. No variable, folder or personal setting decides what it
        loads (``-I``)."""
        limits = self._limits
        numbers = (limits.cpu_seconds, limits.wall_seconds, limits.memory_mb, limits.answer_mb)
        return [sys.executable, "-I", "-m", "aadhi_sdk.sandbox", self._work, *map(str, numbers)]

    def _start(self) -> None:
        ours, theirs = socket.socketpair()
        with theirs:
            self._starter = subprocess.Popen(  # noqa: S603 - our interpreter and a name from our code
                self.command(),
                stdin=theirs.fileno(), stdout=subprocess.DEVNULL, env={}, cwd="/", close_fds=True,
            )  # fmt: skip
        self._control = ours

    def _stop(self) -> None:
        if self._control is not None:
            self._control.close()
        if self._starter is not None:
            self._starter.kill()
            self._starter.wait()
        self._starter = self._control = None

    def close(self) -> None:
        with self._lock:
            self._stop()

    def run(self, job: bytes) -> bytes:
        if platform.system() != "Linux" or platform.machine() not in _CALLS:
            raise SandboxError("UNAVAILABLE")
        channel, theirs = socket.socketpair()
        ended, told = socket.socketpair()
        with channel, ended:
            # A little longer than the starter waits, which can say what happened.
            patience = self._limits.wall_seconds + 30
            channel.settimeout(patience)
            ended.settimeout(patience)
            try:
                with theirs, told:
                    self._hand_over(theirs, told)
                answer = self._exchange(channel, job)
                word = ended.recv(1)
            except TimeoutError:
                raise SandboxError("TIME") from None
            except OSError as error:
                raise SandboxError("UNAVAILABLE") from error
        if word != _DONE:
            raise SandboxError(_WORDS.get(word, "UNAVAILABLE"))
        if answer is None:
            raise SandboxError("SIZE")
        return answer

    def _exchange(self, channel: socket.socket, job: bytes) -> bytes | None:
        """Send the job and read the answer. None when the answer is larger than allowed."""
        answer = bytearray()
        try:
            channel.sendall(job)
            channel.shutdown(socket.SHUT_WR)
            while piece := channel.recv(_MB):
                answer += piece
                if len(answer) > self._limits.answer_mb * _MB:
                    channel.shutdown(socket.SHUT_RDWR)  # or it would wait to be read
                    return None
        except (BrokenPipeError, ConnectionResetError):
            pass  # the worker ended early; how it ended says why
        return bytes(answer)


if __name__ == "__main__":
    main(sys.argv[1:])
