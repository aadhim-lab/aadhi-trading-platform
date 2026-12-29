# First deployment on a new server

For the owner and whoever operates the beta server. The same steps move the platform to
another provider: nothing here depends on one.

> Never run any of this on a server of the existing AADHI platform. `bootstrap.sh` refuses a
> machine that already hosts a web server, a database or containers, but the rule comes
> first: this platform has its own server (rule 8).

The 30-day beta trades in simulation only. No step here, and no setting on the server, can
turn live trading on.

## What you need before you start

| What | Why |
|---|---|
| A new Ubuntu 24.04 server, 16 GB memory | Everything runs on this one machine during the beta. All memory limits together are about 12 GB |
| Your SSH public key | The only way in after the preparation |
| Two DNS records pointing at the server's address: the domain in `packages/brand/brand.json`, and `api.` in front of it | The web app and the API for the mobile apps. Certificates are issued automatically once these resolve |
| An email address for certificate notices | Let's Encrypt contacts it if a certificate cannot be renewed |
| An `age` key pair made on **your own computer**: `age-keygen -o aadhi-backup.agekey` | Backups are encrypted for this key. Keep the file offline; only its public key (`age1...`) goes to the server |
| A mailbox that sends alerts, and its password | So a failure reaches a person |
| A second place for backups (any S3-compatible bucket), optional on day one | A backup that exists only on the server does not survive losing the server |

## Steps

1. **Print the script the new server runs by itself**, with a commit on `main`:

   ```
   platform/server/make-first-boot.sh --repository <owner>/<repository> --commit <full commit> \
     --ssh-key "<your public key>" --notices <address for certificate notices> \
     --backup-key <your public backup key>
   ```

   It holds no secret.

2. **Install Ubuntu 24.04 with that script** as the provider's post-install (or "user data")
   script. Without such a feature, sign in as `root` and run it there. It installs your key,
   fetches the repository and runs `bootstrap.sh`, which closes every port except SSH, 80 and
   443. Its output is in the provider's log, and `/var/lib/aadhi/bootstrapped` exists when it
   finished. From now on sign in as `aadhi` with your SSH key; `root` sign-in and passwords are off.

3. **Point the two DNS records** at the server's address.

4. **Give the server what only you have**, from your own computer:

   ```
   ssh -t aadhi@<server> sudo /opt/aadhi/repo/platform/server/finish-setup.sh \
     --mailbox <address> --smtp <mail server>:587
   ```

   It asks for the mailbox password (and for the public backup key, if step 1 did not have it), and sends a test message before it
   saves anything. A deployment refuses to start without the mailbox, so that the platform never
   runs unwatched, and backups refuse to run without your key.

5. **Approve the first release** as in [deploy-and-rollback.md](deploy-and-rollback.md): build the
   images, then put the commit into `platform/release`. The server makes every secret itself (they
   never leave it unencrypted), starts the database, runs the migrations, starts everything
   and waits until every service says it is ready.

6. **Prove the backup works**, the same day:

   ```
   sudo /opt/aadhi/repo/platform/backup/backup.sh
   sudo /opt/aadhi/repo/platform/backup/restore-test.sh
   ```

   The second command must end with "restores correctly". Do not skip it.

   To send customers alerts by email, create a second mailbox, never the one of step 4, and run
   `platform/server/customer-mailbox.sh` the same way. Until then the choice is shown as not
   available and nothing is sent ([0087](../adr/0087-alerts-by-email-only-when-asked-for.md)).

7. **Create the first workspace**:

   ```
   sudo /opt/aadhi/repo/platform/server/operator.sh create-workspace \
     --name "<workspace>" --kind INDIVIDUAL --admin-email <you>
   ```

   `INDIVIDUAL` is for one person who trades in simulation themselves. `ORGANIZATION` is for a
   team: its first person administers it, invites the others, and does not trade.

   It prints a one-time invitation. Open `https://<domain>/accept-invitation?token=<token>`.

If the repository or its images become private, the server also needs a read-only deploy key and
`docker login ghcr.io` with a token that has `read:packages`.

## Check from outside

- `https://<domain>/sign-in` shows the sign-in page with a valid certificate.
- `https://api.<domain>/v1/auth/jwks` returns the sign-in keys.
- `https://api.<domain>/internal/v1/service-tokens` returns 404.
- From another machine, only ports 22, 80 and 443 answer.
- Actions, Outside, Run workflow looks at every TCP port and the addresses above from a machine of GitHub, and repeats it weekly.
- `sudo platform/server/status.sh` lists every container as healthy.
