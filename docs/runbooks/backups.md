# Backups and restore

## What is backed up, and when

Every hour, and before every deployment, `platform/backup/backup.sh` writes to
`/var/backups/aadhi/<UTC time>/`:

| File | Content |
|---|---|
| `database.dump.age` | The whole database |
| `roles.sql.age` | The database roles |
| `secrets.tar.age` | `/etc/aadhi/secrets`, so a lost server can be rebuilt with the same keys |
| `rows.txt` | The number of rows of every table at that moment (not secret) |
| `SHA256SUMS` | Checksums of the files above |

Everything sensitive is encrypted with `age` for two readers: **your key**, which is never
on the server, and the **server's restore-test key**, which lets the server prove every night
that the newest backup really restores. Nothing unencrypted is written to disk.

Kept on the server: every backup of the last two days, then one a day, for 14 days. Kept in
the second location (when `AADHI_BACKUP_REMOTE` is set): 35 days.

### The last minutes

A backup is up to an hour old. To lose less, the database also hands over its change log:

| Folder in `/var/backups/aadhi/log/` | Content |
|---|---|
| `base/<UTC time>/` | A full copy of the database files, once a day, kept for three days |
| `wal/` | Every change since then, in pieces of at most one minute |

`platform/backup/ship-log.sh` runs every minute, encrypts the finished pieces for the same two
readers and sends them to the second location.

**The target**: lose at most 5 minutes of data, and be back within 60 minutes. The alarm
**ChangeLogNotShipped** fires when 5 minutes pass without shipping. Two honest limits. A lost
*server* meets this only when the second location is set up; without it the pieces are lost with
the server. And the 60 minutes hold once a new server exists: buying and preparing one takes
as long as your provider takes. The pipeline recovers a lost database with these scripts on
every change and prints how long it took, but with a small database.

## The second location

A backup that exists only on the server does not survive losing the server. Two ways:

**A storage bucket**, or anything else `rclone` reaches: configure `/etc/aadhi/rclone.conf` and set
`AADHI_BACKUP_REMOTE` in `/etc/aadhi/server.env`. Every backup and every piece of the change log
goes there at once. Only this meets the target of 5 minutes when a server is lost.

**Another server that has its own work to do.** It gets the newest backup once a night, between
22:00 and 04:00 UTC, so a lost server costs up to a day of data.

1. On this server, as root: `/opt/aadhi/repo/platform/offsite/copy-offsite.sh setup <its address>`.
   It prints two lines.
2. On the other server, as root: paste them. They add one account that can only hand over a backup,
   limit it to half a processor core, 512 MB of memory and 20 GB of disk, and print a code. No SSH
   setting changes and nothing restarts.
3. Paste the code on this server.

The other server refuses while it has less than 4 GB of memory free, also half way through, and the
next hour is tried. It keeps 14 nights. This server can add one copy a night and cannot read or
delete any. After this server gets a new address, run step 1 again. To undo it on the other server:
`bash /usr/local/lib/aadhi-copies/receiver.sh remove`.

To use a copy, fetch the newest `/var/lib/aadhi-copies/copies/<time>.tar` as root of that server and
unpack it: it holds one backup folder as described above.

## The nightly restore test

`platform/backup/restore-test.sh` checks the checksums, decrypts the newest backup, restores
it into a throwaway database with no network, and compares the row count of every table
with `rows.txt`. Monitoring raises **RestoreTestTooOld** if this has not succeeded for eight
days and **BackupTooOld** if no backup succeeded for 26 hours.

The same timer then runs `recover-to-latest.sh --test`, which replays the change log on the newest
full copy in a throwaway database (**RecoveryTestTooOld**).

## Recover the database to the last minute

For a database that is lost or damaged, on this server or a new one. It does not undo a mistake
somebody made: for that, go back to a backup from before it (next section).

1. Stop everything: `docker ps -q --filter label=com.docker.compose.project=aadhi-quant | xargs docker stop`.
2. If the old database still runs or its files are readable, run `ship-log.sh` first: it saves the
   last pieces. On a new server, copy `log/` from the second location to
   `/var/backups/aadhi/log/` instead, and use your offline key: `AADHI_RESTORE_IDENTITY=<file>`.
3. `sudo platform/backup/recover-to-latest.sh --into aadhi-quant_pgdata_<date>` replays into a new
   volume. The old one is left as it is.
4. Put `AADHI_PGDATA_VOLUME=aadhi-quant_pgdata_<date>` into `/etc/aadhi/server.env`.
5. `sudo platform/server/deploy.sh <the commit that was running> --rollback` starts the same release on
   it (`--rollback` because there is no database to back up first).
6. `sudo platform/backup/ship-log.sh --base`, so that the new database is protected too.
7. Orders whose outcome is not known are marked `UNKNOWN` and looked up, never sent again. Keep
   trading halted until none is left, then check and lift the halt.
8. Remove the old volume when you are sure.

## Restore after losing data (same server)

1. Stop what writes: `docker compose stop` every service except `postgres` (keep the edge
   running if you want the web app to show its unavailable page).
2. Pick the backup folder to return to.
3. Restore into a new, empty database next to the old one, then swap the names:

   ```
   age --decrypt -i /etc/aadhi/restore-test.agekey <folder>/database.dump.age \
     | docker exec -i <postgres container> pg_restore --exit-on-error -U aadhi_admin -d <new database>
   ```

   Keep the old database until the restored one has been checked.
4. Run `deploy.sh <current commit>` so migrations and sign-ins are in place, then check
   `status.sh` and sign in.
5. Write down what happened and what time the data went back to.

## Rebuild on a new server (the old one is gone)

If the old one still runs, use [move-to-another-server.md](move-to-another-server.md): it is one command.

1. Prepare the new server with [first-deploy.md](first-deploy.md), steps 1 to 6.
2. On your own computer, decrypt `secrets.tar.age` from the second location with **your**
   key and copy the result to `/etc/aadhi/secrets` on the new server. With the same keys,
   people's second factors, sessions and the Decision Passport signatures stay valid.
3. Deploy the commit that was running, then restore the database as above.
4. Point the two DNS records at the new server.

## Drill

Once before the beta opens and then every quarter: do "Rebuild on a new server" for real on
a scratch machine, using only the second location and your offline key. A backup nobody has
restored by hand is a hope, not a backup.
