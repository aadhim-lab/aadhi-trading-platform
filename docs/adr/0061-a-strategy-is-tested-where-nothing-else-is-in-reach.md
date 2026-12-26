# 0061. A strategy is tested where nothing else is in reach

Status: Accepted

## Context

Version 3.0 section 8.1, step 3, asks that a strategy version runs in an isolated sandbox: no
credentials, no unrestricted network, limits on processor, memory and time, only approved data.

A strategy here is data and not code (record 0059), so there is nothing of a stranger's to run.
Still the engine worked inside the research service, next to its database password and its
connections. A fault in the engine or in a library it uses would have had all of that in reach,
and a long test took processor time and memory from everybody else's requests.

## Decision

- **Each test gets a process of its own**, for backtests, repeated tests of an autopilot and
  locked evaluations (`backtest/confined.py`). It gets one job, as plain data, gives back plain
  data and ends.
- **`aadhi_sdk.sandbox` makes that process.** A starter with an empty environment loads the
  engine once and copies itself for every job. It never sees a job, so nothing of one person's
  test can be left over for the next.
- **Linux enforces the limits, not our code.** Before the worker reads the job, a system call
  filter leaves it reading and writing its one channel, memory and the clock. It cannot open a
  file, make a connection, start a program, process or thread, or make memory executable. No
  privilege can be gained afterwards.
- **Limits:** 300 seconds of processor time, 900 seconds in all, 512 MB, 64 MB of answer. The
  largest run the service accepts needs well below that. A test that goes past one of them ends
  as failed and says so. The worker gives way to other work on the machine.
- **Only the prices the service collected.** They come from the data service with the caller's
  own permission, and their hash is kept with the result. The worker has no way to others.
- **It fails closed.** Where the filter cannot be set, nothing is tested, never outside the
  sandbox instead. The research service then reports that it is not ready, so a release that
  cannot test strategies does not take over.

## Consequences

- A result is the same to the last digit as without the sandbox. Tests hold every template to it.
- The research service may use 1.5 GB on the server instead of 768 MB: two tests at once, each
  within its own limit.
- The list of allowed calls is written for 64-bit Intel, AMD and ARM machines with Linux. On
  another system strategies cannot be tested; developers there use a container.
- The sandbox shares the machine's Linux with everything else. A fault in Linux itself is outside
  what it protects from.
- Only our own engine runs in it. Running a stranger's code would need a decision of its own.
