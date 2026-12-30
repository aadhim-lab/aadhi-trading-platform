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
- **Strangers cannot hold up signing.** The same process signs every decision. Without a valid
  token a file may have 512 kB (a record of an order has 12 kB or a little more), one is checked at a time,
  seven may wait and the rest get 429. The check runs in a thread. Callers with a token do not
  wait behind strangers, and may send 5 MB as before. The limits per address of the edge proxy
  hold for everybody.
- **The service still says nothing about the record.** It answers with a status, a count and a
  reason. What the record says is read by the page from the visitor's own file, and only after it
  was found genuine. The figures of failed checks are left out, and the line "Not for sharing" is
  shown when the record carries it.
- **The page says what a genuine record does not prove**: whose it is, whether others were left
  out, what came after the copy, and that the decision was good.

## Consequences

- A PDF or a CSV cannot be checked. They are copies for reading.
- A record that somebody holds stays checkable after their access ends, as ADR 0060 says.
- Many strangers at once can make each other wait. They cannot make an order wait.
