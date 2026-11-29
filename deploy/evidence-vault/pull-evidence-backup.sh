#!/bin/bash
# Encrypted off-server copy of the evidence vault, pulled to this computer (run daily by a user timer).
#
# Streams $VAULT from the server over ssh and encrypts it here (AES-256, key derived with PBKDF2) with a key
# file that never leaves this computer. Keeps the last KEEP copies. To restore one:
#   openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass file:$HOME/.config/mulewatch/backup.key \
#       -in evidence-vault-YYYYMMDD.tar.enc | tar -x -C /some/empty/folder
# Keep a copy of the key somewhere safe (not on the server): without it the backups cannot be opened.
set -euo pipefail
HOST=${MW_BACKUP_HOST:-rootserver}
VAULT=${VAULT:-/srv/evidence-vault}
KEY=${MW_BACKUP_KEY:-$HOME/.config/mulewatch/backup.key}
OUT=${MW_BACKUP_DIR:-$HOME/MuleWatch-backups}
KEEP=${KEEP:-30}

umask 077
mkdir -p "$OUT" "$(dirname "$KEY")"
if [ ! -s "$KEY" ]; then
  head -c 48 /dev/urandom | base64 > "$KEY"
  echo "Created a new backup key at $KEY. Keep a copy of it somewhere safe, off the server."
fi
name="evidence-vault-$(date -u +%Y%m%dT%H%MZ).tar.enc"
ssh -o BatchMode=yes "$HOST" "tar -C '$VAULT' -cf - ." |
  openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass file:"$KEY" -out "$OUT/$name.part"
mv "$OUT/$name.part" "$OUT/$name"
(cd "$OUT" && sha256sum "$name" > "$name.sha256")
ls -1t "$OUT"/evidence-vault-*.tar.enc | tail -n +$((KEEP + 1)) | while read -r old; do rm -f "$old" "$old.sha256"; done
echo "$(date -Is) saved $OUT/$name ($(du -h "$OUT/$name" | cut -f1))"
