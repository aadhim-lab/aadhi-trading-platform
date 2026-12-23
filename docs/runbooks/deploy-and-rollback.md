# Deploy and roll back

## Deploy

1. The change is merged to `main` and every check passed, the **Stack** workflow included: it
   runs these same steps, with a backup, a restore and a roll back, on a throwaway machine.
2. Build the images of that commit: on GitHub open Actions, **Images**, **Run workflow**,
   branch `main`. It builds, signs and stores one image per service, the web app and the edge,
   tagged with the newest commit on `main`. Wait until it has finished and use the commit
   shown on that run. A roll back needs no new build: those images are already stored.
3. On the server:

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

This starts the images of the release that ran before. It does **not** undo database
migrations. That is safe because of one rule every migration follows:

> A migration must keep the previous release working. Add columns and tables first; remove
> or rename only in a later release, after nothing uses the old shape.

If the data itself has to go back in time, that is a restore, not a rollback: see
[backups.md](backups.md). During the beta all trading is simulated, so a restore loses
simulated activity only; say so to the people affected.

## What a deployment never does

- It never turns live trading on. No setting exists for it.
- It never deploys a commit that is not on `main`.
- It never runs without a backup taken first (except the very first deployment).
- It never touches any server but the one it is run on.
