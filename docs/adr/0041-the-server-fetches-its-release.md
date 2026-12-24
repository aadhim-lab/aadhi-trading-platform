# 0041. The server fetches its release

Status: Accepted, 24 December 2026

## Context

Record 0017 let a person start every deployment on the server. That needs somebody with SSH
access at every release. The usual alternative, a pipeline that signs in to the server, needs a
key to the server stored outside it, and whoever gets that key has the server.

## Decision

`platform/release` on `main` names the commit that should run. Every five minutes the server
reads that file from GitHub and, when it changed, runs the same `deploy.sh` as before: backup,
images of that commit, migrations, readiness. Releasing is a reviewed pull request, and the
history of the file is the list of releases.

- **Nothing reaches in.** Only SSH, 80 and 443 are open, SSH is for the owner's key alone, and no
  key to the server exists in GitHub or anywhere else.
- **A release that does not start is undone.** The server returns to the release before it, does
  not try the same commit again, and the alert ReleaseNotRunning fires. Migrations stay, which is
  safe because each keeps the previous release working.
- **A new server prepares itself.** `make-first-boot.sh` prints a script without secrets that any
  provider can run after installing Ubuntu 24.04. It is not tied to one provider, so moving means:
  new server, restore, change the two DNS records.
- **Two things stay with the owner**: the public half of the backup key and the mailbox for alerts.
  `finish-setup.sh` asks for them on the server, so neither passes through a chat or a repository.
  Nothing is deployed before both are there.

## Consequences

- Whoever can merge to `main` can release. Before the product opens beyond the beta, `main` needs
  a required review by a second person, and the server should check the image signatures (WP-20).
- The scripts on the server belong to `root`; the operator account can run them but not change them.
- Changed timers and system settings still need `bootstrap.sh` to be run again.
