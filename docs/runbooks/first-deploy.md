# First deployment on the new server

For the owner and whoever operates the beta server. Nothing in this repository deploys by
itself: every step below is run by a person, on the **new** server bought for this platform.

> Never run any of this on a server of the existing AADHI platform. `bootstrap.sh` refuses a
> machine that already hosts a web server, a database or containers, but the rule comes
> first: this platform has its own server (rule 8).

The 30-day beta trades in simulation only. No step here, and no setting on the server, can
turn live trading on.

## What you need before you start

| What | Why |
|---|---|
| A new Ubuntu 24.04 server, 8 GB memory or more, with your SSH public key installed for `root` | Everything runs on this one machine during the beta |
| Two DNS records pointing at the server's address: the domain in `packages/brand/brand.json`, and `api.` in front of it | The web app and the API for the mobile apps. Certificates are issued automatically once these resolve |
| An email address for certificate notices | Let's Encrypt contacts it if a certificate cannot be renewed |
| An `age` key pair made on **your own computer**: `age-keygen -o aadhi-backup.agekey` | Backups are encrypted for this key. Keep the file offline; only its public key (`age1...`) goes to the server |
| A read-only registry token (GitHub: a token with `read:packages`), only if the images are private | The server pulls the images the pipeline built. They are public while the repository is, and then no token is needed |
| A read-only deploy key for this repository | The server checks out the commit being deployed |
| Where alerts should go (an SMTP account) | So a failure reaches a person |
| A second place for backups (any S3-compatible bucket), optional on day one | A backup that exists only on the server does not survive losing the server |

## Steps

1. **Copy the preparation script to the server and run it** (as `root`, once):

   ```
   scp -r platform root@<server>:/root/platform
   ssh root@<server> bash /root/platform/server/bootstrap.sh --new-server
   ```

   From now on sign in as `aadhi` with your SSH key. `root` sign-in and passwords are off.

2. **Check out the repository** with the deploy key:

   ```
   git clone git@github.com:<owner>/<repository>.git /opt/aadhi/repo
   ```

3. **Write the server's settings** to `/etc/aadhi/server.env` (as root, mode 0640). None of
   these is a secret:

   ```
   AADHI_REGISTRY=ghcr.io/<owner>/<repository>
   AADHI_ACME_EMAIL=<address for certificate notices>
   # AADHI_BACKUP_REMOTE=offsite:<bucket>     once /etc/aadhi/rclone.conf exists
   ```

4. **Only if the images are private, sign in to the image registry** as root: `docker login ghcr.io -u <user>` and paste the
   read-only token.

5. **Give the server your backup public key**: put the `age1...` line in
   `/etc/aadhi/backup-recipients.txt`. The first deployment adds the server's own
   restore-test key next to it. Backups refuse to run until your key is there.

6. **Say where alerts go**: copy `platform/monitoring/alertmanager.example.yml` to
   `/etc/aadhi/alertmanager/alertmanager.yml`, fill it in, and put the SMTP password in
   `/etc/aadhi/alertmanager/smtp-password` (owner 65534, mode 0400). A deployment refuses to
   start without this file, so that the platform never runs unwatched.

7. **Deploy** the newest commit of `main`. First build its images: on GitHub open Actions,
   Images, **Run workflow**, branch `main`, and wait until it has finished (a few minutes).
   Then, with the commit shown on that run:

   ```
   sudo /opt/aadhi/repo/platform/server/deploy.sh <full commit>
   ```

   It makes every secret on the server (they never leave it unencrypted), starts the
   database, runs the migrations, starts everything and waits until every service says it is
   ready.

8. **Prove the backup works**, the same day:

   ```
   sudo /opt/aadhi/repo/platform/backup/backup.sh
   sudo /opt/aadhi/repo/platform/backup/restore-test.sh
   ```

   The second command must end with "restores correctly". This is the first time the
   restore runs against the real database image, so do not skip it.

9. **Create the first workspace**:

   ```
   sudo /opt/aadhi/repo/platform/server/operator.sh create-workspace \
     --name "<workspace>" --kind ORGANIZATION --admin-email <you>
   ```

   It prints a one-time invitation. Open `https://<domain>/accept-invitation?token=<token>`.

## Check from outside

- `https://<domain>/sign-in` shows the sign-in page with a valid certificate.
- `https://api.<domain>/v1/auth/jwks` returns the sign-in keys.
- `https://api.<domain>/internal/v1/service-tokens` returns 404.
- From another machine, only ports 22, 80 and 443 answer.
- `sudo platform/server/status.sh` lists every container as healthy.
