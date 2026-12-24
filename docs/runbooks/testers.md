# Testers of the closed beta

## Invite

On the server, with all addresses in one command:

```
sudo /opt/aadhi/repo/platform/server/operator.sh invite-testers a@example.com b@example.com
```

It prints one link for each person. Send each person only their own link, in a private message. A
link works once and for seven days. The person opens it, reads and agrees to the notice, chooses a
password and sets up an authenticator app. After that they sign in on the web or in the phone app.

If a link has run out, or went to the wrong person, invite them again: the
earlier link stops working. If the wrong person has already used the link, remove the person first,
then invite them again.
A lost authenticator: `operator.sh reset-mfa --email a@example.com`.

## Remove

```
sudo /opt/aadhi/repo/platform/server/remove-person.sh a@example.com
```

It asks for the address again, deletes the person and everything they did here from every service,
and repeats that after eleven minutes, when no old sign-in can be open any more. This cannot be
undone. Copies in older backups are gone after 35 days at most.

After restoring a backup, run `remove-person.sh --again`: the backup may still hold people who were
removed since.
