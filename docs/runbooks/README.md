# Runbooks

Owner: WP-03 and WP-20. One file per operational procedure. A runbook is added in the same
pull request as the thing it operates.

| Runbook | When |
|---|---|
| [first-deploy.md](first-deploy.md) | Setting up the new beta server, once |
| [deploy-and-rollback.md](deploy-and-rollback.md) | Every release, and going back to the previous one |
| [backups.md](backups.md) | What is backed up, the nightly restore test, restoring, rebuilding on a new server |
| [secrets.md](secrets.md) | What each secret is and how to rotate it |
| [alerts.md](alerts.md) | What each alert means and what to do |

Still to come with their features: kill switch drill and incident response (WP-20).
