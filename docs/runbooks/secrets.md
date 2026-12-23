# Secrets on the server

Every secret is a file in `/etc/aadhi/secrets`, made on the server by
`platform/server/init-secrets.sh`, readable only by the one container that uses it. No
secret is in the repository, in an image, in a command line or in an environment variable.

| File | Used by | If it leaks |
|---|---|---|
| `postgres_admin_password` | Database administrator (deploy, backup) | Full database access from inside the server |
| `database_url_<service>` | That service only | That service's own schema |
| `service_secret_<service>` | That service (control included), to get its service token | Impersonating that service inside the private network |
| `control_service_secret_hashes` | Control (hashes only) | Nothing usable |
| `control_signing_key` | Control: signs sign-in tokens | Forged sign-in tokens until rotated |
| `control_data_key` | Control: encrypts second-factor secrets | With the database, people's second factors |
| `risk_signing_key` | Risk: signs every halt | Forged halt records until replaced |
| `passport_keys` | Passport: signs every recorded decision | Forged records until revoked |
| `redis_password`, `postgres_monitor_password` | Cache, database monitoring | Low |

## Rotating

- **A database password or service secret**: delete the file, run `init-secrets.sh`, then
  `deploy.sh <current commit>`. The service restarts with the new value.
- **The sign-in signing key**: publish the old public key as retired first
  (`AADHI_CONTROL_RETIRED_KEYS`, see `services/control/README.md`), replace
  `control_signing_key`, deploy. Tokens signed with the old key stay valid for at most ten
  minutes.
- **The Passport key**: `python -m aadhi_passport.keys rotate` on the existing file (see
  `services/passport/README.md`), then `deploy.sh <current commit>` so the service restarts
  with it. The old key's period ends at that restart, which the service records in its
  database; what it signed between the rotation and the restart stays verifiable, and
  after the restart the old key can sign nothing. Restart every Passport instance: one
  left running with the old file answers 503 to every write. Old records stay verifiable
  with the retired key.
- **The data key** cannot simply be replaced: second-factor secrets are encrypted with it.
  Treat a leak as an incident: replace the key and have every person enrol their second
  factor again (`operator.sh reset-mfa`).

After any rotation run `backup.sh` so the encrypted copy of the secrets matches the server.
