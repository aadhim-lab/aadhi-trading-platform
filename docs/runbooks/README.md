# Runbooks

Owner: WP-03 and WP-20. One file per operational procedure. A runbook is added in the same
pull request as the thing it operates.

| Runbook | When |
|---|---|
| [first-deploy.md](first-deploy.md) | Setting up the new beta server, once |
| [testers.md](testers.md) | Inviting people to the closed beta, and removing them with their data |
| [deploy-and-rollback.md](deploy-and-rollback.md) | Every release, and going back to the previous one |
| [backups.md](backups.md) | What is backed up, the nightly restore test, restoring, rebuilding on a new server |
| [move-to-another-server.md](move-to-another-server.md) | Changing the provider or the server, with one command |
| [secrets.md](secrets.md) | What each secret is and how to rotate it |
| [alerts.md](alerts.md) | What each server alarm means and what to do |
| [connectors-and-legal-rules.md](connectors-and-legal-rules.md) | Stopping new orders at a connector or in a kind of market, and giving either an end date |
| [incidents.md](incidents.md) | What to do when something goes wrong: venue outage, uncertain order, old prices, loss, leak, AI outage, lost server, failing app |
