# Deploy and roll back

## Deploy

1. The change is merged to `main` and every check passed, the **Stack** workflow included: it
   runs these same steps, with a backup, a restore and a roll back, on a throwaway machine.
2. Build the images of that commit: on GitHub open Actions, **Images**, **Run workflow**,
   branch `main`. It builds, signs and stores one image per service, the web app and the edge,
   tagged with the newest commit on `main`. Wait until it has finished and use the commit
   shown on that run. A roll back needs no new build: those images are already stored.
3. Put that commit into `platform/release`, through a pull request. Within about five minutes
   after the merge the server moves to it. If it does not start, the server goes back to the
   release before it, does not try that commit again, and the alert **ReleaseNotRunning** fires.

To watch it: `journalctl -u aadhi-release.service -f`. A person can still deploy by hand; then change
`platform/release` to the same commit, or the server moves away again when that file changes:

   ```
   sudo /opt/aadhi/repo/platform/server/deploy.sh <full commit>
   ```

What the script does, in order: takes a backup; checks that the commit is on `main` and
checks it out; pulls its images; makes any missing secret; makes sure every service has its
database role and schema; runs each service's migrations with that service's own role;
starts everything; waits until every service answers ready; records the release in
`/var/lib/aadhi/releases.log`.

If a service does not become ready the script says which one and exits with an error. The
previous containers of the other services keep running. Look at
`docker compose logs <service>`, then fix forward or roll back.

## Roll back

```
sudo /opt/aadhi/repo/platform/server/rollback.sh
```

After a deployment that failed, this returns to the release that ran before it. Then put the commit
that should run into `platform/release`.

This starts the images of the release that ran before. It does **not** undo database
migrations. That is safe because of one rule every migration follows:

> A migration must keep the previous release working. Add columns and tables first; remove
> or rename only in a later release, after nothing uses the old shape.

Going back is meant for the minutes after a deployment. The old release starts on the new
tables, but it does not know what the new one has written since. One known case: a release
before 675fcfb books a future that a later release has already settled as if it had been paid
in full. Once such a settlement exists, fix forward instead of going back past 675fcfb.

Going back to a release from before alerts by email (ADR 0087) is safe. Its tables stay and
nothing else changes shape. While the older release runs:

- No email is sent and Settings does not offer them. Alerts in the app go on as before.
- The mailbox stays in `server.env` and the secrets, unused, and works again after going forward.
- People's choices are kept. What happened in the meantime is not sent later, an email that
  waited is sent if it is less than 12 hours old, and a summary that is over 6 hours late is
  left out.
- Somebody an administrator removes in that time gets no email either, but their choice is not
  deleted. If they are added again later, it still counts.

If the data itself has to go back in time, that is a restore, not a rollback: see
[backups.md](backups.md). During the beta all trading is simulated, so a restore loses
simulated activity only; say so to the people affected.

## What a deployment never does

- It never turns live trading on. No setting exists for it.
- It never deploys a commit that is not on `main`.
- It never runs without a backup taken first (except the very first deployment).
- It never touches any server but the one it is run on.
