# Evidence vault and off-server backup

**On the server (root):** a write-once copy of every evidence file, out of the app's reach.

```bash
install -m 700 deploy/evidence-vault/evidence-vault.sh /usr/local/sbin/mulewatch-evidence-vault
install -m 644 deploy/evidence-vault/evidence-vault.{service,timer} /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now evidence-vault.timer
systemctl start evidence-vault.service && journalctl -u evidence-vault -n 3
```

- Hourly, each new file under `backend/data/evidence` and `backend/data/media` is copied to
  `/srv/evidence-vault/files/` and made immutable (`chattr +i`, root-only folder). The app's user cannot change or
  delete it, and neither can anyone who takes over the app.
- A live file that no longer matches its vaulted copy is listed in `/srv/evidence-vault/manifests/changed-*.txt`
  and logged as a warning (`journalctl -t evidence-vault`).
- Daily: a copy of the database (evidence hashes and the hash-chained audit log) and `vault-YYYYMMDD.sha256`, a
  SHA-256 list of the whole vault. Database copies are kept 60 days; evidence files are never removed.
- To remove a vaulted file deliberately (court order, mistake), root runs `chattr -i <file>` first.

**On another computer:** an encrypted daily copy of the vault.

```bash
deploy/evidence-vault/pull-evidence-backup.sh       # ssh to the server, encrypt here, keep the last 30
```

The first run creates the key `~/.config/mulewatch/backup.key`. **Keep a copy of it off the server**: without it
the backups can't be opened. The script's header shows how to restore. To run it daily, use a user timer
(`~/.config/systemd/user/mulewatch-evidence-backup.{service,timer}`, `Persistent=true` so a day the computer was
off is caught up at the next start).
