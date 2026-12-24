# Move to another server

For changing the provider, or for a bigger or newer server. Everything comes along: accounts,
orders, decision records, sign-ins, second factors, settings and the web certificate. Nothing
here depends on a provider. If the old server is lost, use "Rebuild on a new server" in
[backups.md](backups.md) instead.

The platform is offline from the moment the old server stops until the new one has started and
DNS points at it. The command prints the time of each step.

## Steps

1. **Prepare the new server** with [first-deploy.md](first-deploy.md), steps 1 and 2. Not the
   DNS records, not `finish-setup.sh` and no workspace: those come from the old server.

2. **On the new server, as root** (the provider's browser terminal is fine):

   ```
   /opt/aadhi/repo/platform/server/move.sh from <address of the old server>
   ```

   It prints one line that starts with `/opt/aadhi/repo/platform/server/move.sh allow`.

3. **On the old server, as root**, paste that line. It answers with a code (`SHA256:...`) and
   changes nothing else. Type or paste the code on the new server and press Enter.

4. **Wait for `MOVED`.** The new server fetches the images while the old one still runs, then
   stops the old one, brings the data over, compares the number of rows of every table, starts
   the same release and makes a first backup.

5. **Point the two DNS records** at the new server, and check from outside as in
   [first-deploy.md](first-deploy.md). If the domain has an old address in more than one place,
   change all of them.

6. **Keep the old server, stopped, for some days.** Then have it erased by the provider: it still
   holds the data and the keys.

## If it does not work

The command empties the new server again and starts the old one, which carries on as before.
Read the message, repair the cause and start again at step 2.

If the new server could not reach the old one any more, it says so. Then run this on the old
server, as root:

```
/opt/aadhi/repo/platform/server/move.sh stay
```

The same command goes back after a move that worked, as long as nobody has used the new server
yet. Stop the new server first. What was written on the new server is not brought back.

## What keeps it safe

- The new server may ask the old one for its data for 24 hours, with a key that can do nothing
  else. The permission is removed when the move ends, whichever way it ends.
- The code in step 3 proves that the new server talks to the right machine.
- What is sent is encrypted for a key that exists only on the new server, only during the move.
- A server that handed its data over refuses to start a release, so that two copies never run.
- The pipeline does this move between two separate machines on every change, and also one that
  fails half way (`platform/ci/stack-check.sh`).
