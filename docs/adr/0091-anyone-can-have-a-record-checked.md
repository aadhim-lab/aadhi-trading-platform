# 0091. Anyone can have a record checked, without an account

Status: Accepted

## Context

A signed record is worth something when the person who is shown it can check it. Until now that took
an account, or a program run by hand with the public keys. The people a record is shown to, such as
a friend, an accountant or an institution, have neither.

## Decision

- **The check is open.** `POST /v1/passport/verify` needs no token, and the web app has a page for
  it, `/check-record`, linked from the sign-in page and from every signed record that may be shared.
- **There is one verifier.** The page sends the file and the service checks it. A second verifier
  in the browser would have to hash and read JSON exactly as the first does, and the two would
  differ one day. Whoever does not want to send the file runs the program offline, as before.
- **The file is checked as it stands.** The browser sends its text untouched. A name that stands
  twice in one object is refused as altered, because a program and a person can read different
  values there.
- **Checks run in processes of their own.** The same service signs every decision, and a check
  in a thread of it made signing wait: 5 ms became 140 ms beside a flood of large files. So one
  process checks for strangers and one for callers with a valid token, such as a replay, which
  then does not wait behind strangers. They are given the file and the public keys, not the
  settings or the signing key of the service, and the signer goes first when the processor is
  short. One file is checked at a time in each.
- **Sizes and queues are small.** A record of an order has 12 kB or a little more. A stranger may
  send 512 kB and somebody with a token 1 MB (it was 5 MB). Seven strangers may wait and the
  rest get 429. The limits per address of the edge proxy hold for everybody.
- **The service still says nothing about the record.** It answers with a status, a count and a
  reason. What the record says is read by the page from the visitor's own file, and only after it
  was found genuine. The figures of failed checks are left out, and the line "Not for sharing" is
  shown when the record carries it.
- **The page says what a genuine record does not prove**: whose it is, whether others were left
  out, what came after the copy, and that the decision was good.

## Consequences

- A PDF or a CSV cannot be checked. They are copies for reading.
- A record that somebody holds stays checkable after their access ends, as ADR 0060 says.
- Many strangers at once make each other wait, and hardly make an order wait. Measured with 12
  strangers who asked without pause for 8 seconds, files up to 512 kB, PostgreSQL, 4 processors:
  signing one event took 7 ms in the middle and 9 ms at the 95th percentile when quiet, and 7 and
  at most 12 ms beside them. With the checks in a thread it was 129 to 185 and up to 257 ms.
- Each of the two processes takes about 65 MB once it is used. If memory runs out, they end
  before the service does, the caller gets 503 and the next check starts a new one.
- They still share the processors of the server with everything else.
