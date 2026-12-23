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

What this means in a loss: at most one hour of data during the beta. The tighter target of
Version 3.0 (five minutes, by shipping the database log continuously) belongs to the
production topology of phase 3 and is not claimed here.

## The nightly restore test

`platform/backup/restore-test.sh` checks the checksums, decrypts the newest backup, restores
it into a throwaway database with no network, and compares the row count of every table
with `rows.txt`. Monitoring raises **RestoreTestTooOld** if this has not succeeded for eight
days and **BackupTooOld** if no backup succeeded for 26 hours.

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
